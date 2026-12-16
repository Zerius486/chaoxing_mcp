"""Read-only parsers for Chaoxing exam lists with strict non-trigger review gates."""

import hashlib
import re
from datetime import datetime
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from .assignments import parse_deadline_iso

_UNSAFE_EXAM_URL_RE = re.compile(
    r"(?:startExam|enterExam|reVersionTestStartNew|testPaperNew|doExam|takeExam|gotoExam)",
    re.I,
)
_VIEW_EXAM_URL_RE = re.compile(
    r"(?:look|view|check|mark|score|review|yipiyue|result)",
    re.I,
)


def is_safe_exam_review_url(url: str) -> bool:
    """Return True iff the exam URL points strictly to a read-only review/result page."""
    if not url:
        return False
    if _UNSAFE_EXAM_URL_RE.search(url):
        return False
    if _VIEW_EXAM_URL_RE.search(url):
        return True
    query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    return any(query.get(k) == "1" for k in ("view", "look", "isview"))


def _normalize_exam_status(raw: str, has_score: bool = False) -> str:
    txt = raw.strip()
    if any(k in txt for k in ("已批阅", "查看试卷", "已完成", "查看详情")):
        return "graded"
    if any(k in txt for k in ("已交卷", "已提交", "待批阅")):
        return "submitted"
    if any(k in txt for k in ("进行中", "正在考试", "继续考试")):
        return "in_progress"
    if any(k in txt for k in ("已过期", "已截止", "缺考", "已结束")):
        return "expired"
    if any(k in txt for k in ("未开始", "待考试", "未交", "去考试", "参加考试", "开始考试")):
        return "not_started"
    if has_score:
        return "graded"
    return "unknown"


def _extract_exam_url(node: Tag, base_url: str) -> str:
    raw = str(node.get("data") or node.get("data-url") or "").strip()
    if raw and ("/" in raw or raw.startswith("http")):
        return urljoin(base_url, raw)
    for link in node.select("a[href]"):
        href = str(link.get("href") or "").strip()
        if href and not href.startswith(("javascript:", "#")):
            return urljoin(base_url, href)
    onclick = str(node.get("onclick") or "")
    m = re.search(r"""['"]((?:https?://|/)[^'"]+)['"]""", onclick)
    if m:
        return urljoin(base_url, m.group(1))
    return ""


def parse_exams_list(
    html: str, url: str, now: datetime | None = None
) -> dict:
    """Parse mooc2 or legacy Chaoxing exam listing HTML."""
    soup = BeautifulSoup(html, "html.parser")
    rows: list[Tag] = soup.select(
        ".bottomList ul > li, .examList li, ul.ulDiv > li, li[onclick]"
    )
    if not rows:
        rows = [tr for tr in soup.select("table tbody tr, table tr") if not tr.select("th")]

    items: list[dict] = []
    seen_ids: set[str] = set()

    for idx, row in enumerate(rows, 1):
        detail_url = _extract_exam_url(row, url)
        title_el = row.select_one(
            ".mark_name, .overHidden2, p.title, .title, h3, a[title], p"
        )
        title = (
            str(title_el.get("title") or title_el.get_text(" ", strip=True))
            if title_el
            else ""
        ).strip()
        if not title:
            continue

        query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(detail_url).query).items()}
        exam_id = (
            str(row.get("data-examid") or row.get("data-id") or "").strip()
            or query.get("examid", "")
            or query.get("testpaperid", "")
            or query.get("id", "")
        )
        if not exam_id:
            seed = detail_url or f"{idx}:{title}"
            exam_id = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
        if exam_id in seen_ids:
            continue
        seen_ids.add(exam_id)

        status_el = row.select_one(".status, .examStatus, .state")
        raw_status = status_el.get_text(" ", strip=True) if status_el else ""
        if not raw_status:
            for sp in row.select("span, a"):
                st = sp.get_text(" ", strip=True)
                if any(
                    k in st
                    for k in (
                        "已批阅",
                        "查看试卷",
                        "已交卷",
                        "已提交",
                        "待批阅",
                        "进行中",
                        "继续考试",
                        "未开始",
                        "待考试",
                        "去考试",
                        "已过期",
                        "已截止",
                        "缺考",
                    )
                ):
                    raw_status = st
                    break

        score_el = row.select_one(".score, .fs, .mark_score")
        score = score_el.get_text(" ", strip=True) if score_el else ""
        if not score:
            m_sc = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*分", row.get_text(" ", strip=True))
            if m_sc:
                score = m_sc.group(1)

        start_time = ""
        deadline = ""
        for node in row.select(".time, .deadline, span, p"):
            t = node.get_text(" ", strip=True)
            if "开始" in t and not start_time:
                start_time = t
            if any(k in t for k in ("截止", "结束", "剩余")) and not deadline:
                deadline = t
        if not deadline:
            deadline = start_time

        deadline_iso = parse_deadline_iso(deadline, now=now)
        status = _normalize_exam_status(raw_status, has_score=bool(score))
        can_view_paper = status in ("graded", "submitted") and is_safe_exam_review_url(
            detail_url
        )

        items.append(
            {
                "exam_id": exam_id,
                "title": title,
                "status": status,
                "raw_status": raw_status,
                "score": score,
                "start_time": start_time,
                "deadline": deadline,
                "deadline_iso": deadline_iso,
                "detail_url": detail_url,
                "can_view_paper": can_view_paper,
            }
        )

    recognized = bool(
        items
        or soup.select_one(
            ".bottomList, .examList, ul.ulDiv, input[name='examEnc'], #examEnc"
        )
        or any(k in html for k in ("暂无考试", "没有考试"))
    )

    return {
        "recognized": recognized,
        "exams": items,
    }
