"""Read-only parsers for Chaoxing assignment lists and deadline strings."""

import hashlib
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

_CHINA_TZ = timezone(timedelta(hours=8))

_ABS_DT_RE = re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?")
_REL_DT_RE = re.compile(
    r"(?:剩余|距离截止|截止还剩)[：:\s]*"
    r"(?:(\d+)\s*天)?\s*(?:(\d+)\s*小时)?\s*(?:(\d+)\s*分(?:钟)?)?"
)


def parse_deadline_iso(text: str, now: datetime | None = None) -> str:
    """Parse absolute or relative Chaoxing deadline strings into ISO-8601 format."""
    if not text:
        return ""
    tz = now.tzinfo if (now is not None and now.tzinfo is not None) else _CHINA_TZ

    m_abs = _ABS_DT_RE.search(text)
    if m_abs:
        year, month, day, hour, minute, second = (
            int(m_abs.group(1)),
            int(m_abs.group(2)),
            int(m_abs.group(3)),
            int(m_abs.group(4)),
            int(m_abs.group(5)),
            int(m_abs.group(6) or 0),
        )
        try:
            dt = datetime(year, month, day, hour, minute, second, tzinfo=tz)
            return dt.isoformat(timespec="seconds")
        except ValueError:
            return ""

    m_rel = _REL_DT_RE.search(text)
    if m_rel and any(m_rel.groups()):
        days = int(m_rel.group(1) or 0)
        hours = int(m_rel.group(2) or 0)
        minutes = int(m_rel.group(3) or 0)
        base = now or datetime.now(tz)
        if base.tzinfo is None:
            base = base.replace(tzinfo=tz)
        target = base + timedelta(days=days, hours=hours, minutes=minutes)
        return target.isoformat(timespec="seconds")

    return ""


def _normalize_assignment_status(raw: str, has_score: bool = False) -> str:
    txt = raw.strip()
    if any(k in txt for k in ("打回", "重做", "退回")):
        return "redo"
    if any(k in txt for k in ("已批阅", "已完成", "查看")):
        return "graded"
    if any(k in txt for k in ("待批阅", "已提交", "已交")):
        return "submitted"
    if any(k in txt for k in ("已过期", "已截止", "过期")):
        return "expired"
    if any(k in txt for k in ("未交", "未提交", "待提交", "去提交", "做作业", "去完成")):
        return "unsubmitted"
    if has_score:
        return "graded"
    return "unknown"


def _extract_detail_url(node: Tag, base_url: str) -> str:
    raw = str(node.get("data") or node.get("data-url") or "").strip()
    if raw and ("/" in raw or raw.startswith("http")):
        return urljoin(base_url, raw)
    link = node.select_one("a[href]")
    if link:
        href = str(link.get("href") or "").strip()
        if href and not href.startswith(("javascript:", "#")):
            return urljoin(base_url, href)
    onclick = str(node.get("onclick") or "")
    m = re.search(r"""['"]((?:https?://|/)[^'"]+)['"]""", onclick)
    if m:
        return urljoin(base_url, m.group(1))
    return ""


def parse_assignments_list(
    html: str, url: str, now: datetime | None = None
) -> dict:
    """Parse mooc2 or legacy Chaoxing assignment listing HTML."""
    soup = BeautifulSoup(html, "html.parser")
    rows: list[Tag] = soup.select(
        'li[onclick*="goTask"], .bottomList ul > li, .workList li, .work-list li, ul.ulDiv > li'
    )
    if not rows:
        rows = [tr for tr in soup.select("table tbody tr, table tr") if not tr.select("th")]

    items: list[dict] = []
    seen_ids: set[str] = set()

    for idx, row in enumerate(rows, 1):
        detail_url = _extract_detail_url(row, url)
        title_el = row.select_one(
            ".mark_name, .overHidden2, p.title, .title, h3, a[title], .titTxt a, p"
        )
        title = (
            str(title_el.get("title") or title_el.get_text(" ", strip=True))
            if title_el
            else ""
        ).strip()
        if not title:
            continue

        query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(detail_url).query).items()}
        work_id = (
            str(row.get("data-workid") or row.get("workid") or "").strip()
            or query.get("workid", "")
            or query.get("id", "")
        )
        if not work_id:
            seed = detail_url or f"{idx}:{title}"
            work_id = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
        if work_id in seen_ids:
            continue
        seen_ids.add(work_id)

        status_el = row.select_one(".status, .workStatus, .state, .fr.state, .pt5")
        raw_status = status_el.get_text(" ", strip=True) if status_el else ""
        if not raw_status:
            for sp in row.select("span"):
                st = sp.get_text(" ", strip=True)
                if any(
                    k in st
                    for k in ("未交", "未提交", "已交", "已提交", "批阅", "打回", "过期", "截止", "查看")
                ):
                    raw_status = st
                    break

        score_el = row.select_one(".score, .fs, .mark_score")
        score = score_el.get_text(" ", strip=True) if score_el else ""
        if not score:
            m_sc = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*分", row.get_text(" ", strip=True))
            if m_sc:
                score = m_sc.group(1)

        deadline = ""
        for node in row.select(".time, .deadline, .fr, span, p"):
            t = node.get_text(" ", strip=True)
            if any(k in t for k in ("剩余", "截止", "时间")) or _ABS_DT_RE.search(t):
                if parse_deadline_iso(t, now=now) or "剩余" in t or "截止" in t:
                    deadline = t
                    break
        if not deadline:
            full_text = row.get_text(" ", strip=True)
            m_abs = _ABS_DT_RE.search(full_text)
            m_rel = _REL_DT_RE.search(full_text)
            if m_rel:
                deadline = m_rel.group(0)
            elif m_abs:
                deadline = m_abs.group(0)

        deadline_iso = parse_deadline_iso(deadline, now=now)
        status = _normalize_assignment_status(raw_status, has_score=bool(score))

        items.append(
            {
                "work_id": work_id,
                "title": title,
                "status": status,
                "raw_status": raw_status,
                "score": score,
                "deadline": deadline,
                "deadline_iso": deadline_iso,
                "detail_url": detail_url,
            }
        )

    recognized = bool(
        items
        or soup.select_one(
            ".bottomList, .workList, .work-list, ul.ulDiv, input[name='workEnc'], #workEnc"
        )
        or any(k in html for k in ("暂无作业", "没有作业"))
    )

    return {
        "recognized": recognized,
        "assignments": items,
    }
