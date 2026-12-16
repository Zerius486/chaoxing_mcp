"""Read-only parsers for Chaoxing course chapters, menus, and study cards."""

import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from .materials import is_materials_url, update_query
from .quizzes import (  # noqa: F401 - re-exported for compatibility
    ANSWER_TYPE_NAMES,
    _clean_text,
    _detect_font_obfuscation,
    _detect_quiz_status,
    _extract_answer_text,
    _extract_images,
    _parse_mooc2_question,
    _parse_timu_question,
    _strip_brackets,
    parse_quiz_page,
)


def _studentstudy_url(
    course_id: str,
    class_id: str,
    chapter_id: str,
    cpi: str = "",
    enc: str = "",
) -> str:
    params = {
        "chapterId": chapter_id,
        "courseId": course_id,
        "clazzid": class_id,
    }
    if cpi:
        params["cpi"] = cpi
    if enc:
        params["enc"] = enc
    return update_query(
        "https://mooc1.chaoxing.com/mooc-ans/mycourse/studentstudy", **params
    )


def parse_course_menu(html: str, url: str) -> dict:
    """Extract course sidebar menu URLs and hidden enc tokens without running JS."""
    soup = BeautifulSoup(html, "html.parser")
    hidden: dict[str, str] = {}
    for inp in soup.select('input[type="hidden"]'):
        val = str(inp.get("value") or "").strip()
        for attr in ("id", "name"):
            key = str(inp.get(attr) or "").strip().lower()
            if key and val and key not in hidden:
                hidden[key] = val

    links: dict[str, str] = {}
    for a in soup.select("a[data-url], a[href]"):
        raw = str(a.get("data-url") or a.get("href") or "").strip()
        if not raw or raw.startswith(("javascript:", "#")):
            continue
        target = urljoin(url, raw)
        path = urlsplit(target).path.lower()
        text = a.get_text(" ", strip=True)
        if "materials" not in links and is_materials_url(target):
            links["materials"] = target
        elif "work" not in links and ("/work/" in path or "作业" in text):
            links["work"] = target
        elif "exam" not in links and ("/exam/" in path or "考试" in text):
            links["exam"] = target
        elif "notice" not in links and ("/notice" in path or "通知" in text or "公告" in text):
            links["notice"] = target

    return {
        "hidden": hidden,
        "work_enc": hidden.get("workenc", ""),
        "exam_enc": hidden.get("examenc", ""),
        "enc": hidden.get("enc", ""),
        "openc": hidden.get("openc", ""),
        "links": links,
    }


def parse_chapters(html: str, url: str) -> dict:
    """Parse course chapter catalog from either mooc2-ans or legacy mooc-ans pages."""
    soup = BeautifulSoup(html, "html.parser")
    query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    course_id = query.get("courseid", "")
    class_id = query.get("clazzid") or query.get("classid", "")
    cpi = query.get("cpi", "")
    enc = query.get("enc", "")

    chapters: list[dict] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()

    units_v2 = soup.select(".chapter_unit")
    if units_v2:
        for unit in units_v2:
            unit_num_el = unit.select_one(
                ".catalog_title.chapter_Thats_bnt .catalog_num"
            )
            unit_title_el = unit.select_one(
                ".catalog_title.chapter_Thats_bnt .catalog_name a span, "
                ".catalog_title.chapter_Thats_bnt .catalog_name a"
            )
            unit_number = unit_num_el.get_text(" ", strip=True) if unit_num_el else ""
            unit_title = (
                str(unit_title_el.get("title") or unit_title_el.get_text(" ", strip=True))
                if unit_title_el
                else ""
            ).strip()

            for item in unit.select('.catalog_level .chapter_item[id^="cur"]'):
                raw_id = str(item.get("id", ""))[3:]
                if not raw_id.isdecimal() or raw_id in seen_ids:
                    continue
                seen_ids.add(raw_id)
                num_el = item.select_one(".catalog_sbar")
                number = num_el.get_text(" ", strip=True) if num_el else ""
                title = str(item.get("title") or "").strip()
                if not title:
                    name_el = item.select_one(".clicktitle")
                    if name_el:
                        full = name_el.get_text(" ", strip=True)
                        title = (
                            full[len(number) :].strip()
                            if number and full.startswith(number)
                            else full
                        )
                tip_el = item.select_one(".bntHoverTips")
                status = tip_el.get_text(" ", strip=True) if tip_el else ""
                if not status:
                    pending_el = item.select_one(".catalog_points_yi, .orangeNew")
                    if pending_el:
                        cnt = pending_el.get_text(" ", strip=True)
                        status = f"未完成任务点({cnt})" if cnt else "未完成"
                chapters.append(
                    {
                        "chapter_id": raw_id,
                        "number": number,
                        "title": title,
                        "unit_number": unit_number,
                        "unit_title": unit_title,
                        "status": status,
                        "url": _studentstudy_url(course_id, class_id, raw_id, cpi, enc),
                    }
                )
        return {
            "recognized": True,
            "chapters": chapters,
            "warnings": warnings,
        }

    units_v1 = soup.select(".units")
    if units_v1:
        for unit in units_v1:
            h2 = unit.select_one("h2.levelfirst")
            unit_number = ""
            unit_title = ""
            if h2:
                unum_el = h2.select_one(".chapterNumber")
                unit_number = unum_el.get_text(" ", strip=True) if unum_el else ""
                a_el = h2.select_one("a")
                if a_el:
                    unit_title = str(a_el.get("title") or "").strip()
                    if not unit_title:
                        full = a_el.get_text(" ", strip=True)
                        unit_title = (
                            full[len(unit_number) :].strip()
                            if unit_number and full.startswith(unit_number)
                            else full
                        )
            for link in unit.select('a[href*="studentstudy"]'):
                href = urljoin(url, str(link.get("href") or ""))
                lq = {k.lower(): v[0] for k, v in parse_qs(urlsplit(href).query).items()}
                cid = lq.get("chapterid") or lq.get("knowledgeid", "")
                if not cid.isdecimal() or cid in seen_ids:
                    continue
                seen_ids.add(cid)
                num_el = link.select_one(".chapterNumber")
                number = num_el.get_text(" ", strip=True) if num_el else ""
                title_el = link.select_one(".articlename")
                title = (
                    str(title_el.get("title") or title_el.get_text(" ", strip=True))
                    if title_el
                    else str(link.get("title") or link.get_text(" ", strip=True))
                ).strip()
                icon_el = link.select_one(".icon em")
                status = ""
                if icon_el:
                    classes = set(icon_el.get("class") or [])
                    if "openlock" in classes:
                        status = "已完成"
                    elif "orange" in classes:
                        cnt = icon_el.get_text(" ", strip=True)
                        status = f"未完成任务点({cnt})" if cnt else "未完成"
                    elif "lock" in classes:
                        status = "未解锁"
                chapters.append(
                    {
                        "chapter_id": cid,
                        "number": number,
                        "title": title,
                        "unit_number": unit_number,
                        "unit_title": unit_title,
                        "status": status,
                        "url": href,
                    }
                )
        return {
            "recognized": True,
            "chapters": chapters,
            "warnings": warnings,
        }

    return {
        "recognized": False,
        "chapters": [],
        "warnings": warnings,
    }


def parse_card_count(html: str) -> int | None:
    """Parse the number of study cards in a chapter from studentstudyAjax HTML."""
    soup = BeautifulSoup(html, "html.parser")
    card_input = soup.select_one("#cardcount, input[name='cardcount']")
    if card_input is not None:
        raw = str(card_input.get("value", "")).strip()
        if raw.isdecimal():
            return int(raw)
    tabs = soup.select('[onclick*="changeDisplayContent"]')
    if tabs:
        return len(tabs)
    if soup.select_one("#chapterId, #chapterIdid"):
        return 0
    return None


def extract_marg(html: str) -> dict | None:
    """Safely extract the JSON object assigned to `mArg = {...}` without running JS."""
    for match in re.finditer(r"\bmArg\s*=\s*\{", html):
        start = match.end() - 1
        depth = 0
        in_str = False
        escaped = False
        for i in range(start, len(html)):
            ch = html[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = html[start : i + 1]
                    try:
                        parsed = json.loads(candidate)
                    except ValueError:
                        break
                    if isinstance(parsed, dict):
                        return parsed
                    break
    return None


def parse_chapter_cards(html: str, base_url: str) -> dict:
    """Extract work/quiz entries, attachment metadata, and rich text from /knowledge/cards."""
    soup = BeautifulSoup(html, "html.parser")
    text_content = ""
    images: list[str] = []
    content_node = soup.select_one(".ans-cc")
    if content_node is not None:
        clone = BeautifulSoup(str(content_node), "html.parser")
        for unwanted in clone.select("script, style, iframe"):
            unwanted.decompose()
        text_content = _clean_text(clone)[:50_000]
        images = _extract_images([clone], base_url)

    marg = extract_marg(html)
    if not marg:
        return {
            "has_marg": False,
            "defaults": {},
            "works": [],
            "attachments": [],
            "text_content": text_content,
            "images": images,
        }

    defaults = marg.get("defaults")
    if not isinstance(defaults, dict):
        defaults = {}

    query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(base_url).query).items()}
    course_id = str(defaults.get("courseid") or query.get("courseid") or "")
    class_id = str(defaults.get("clazzId") or query.get("clazzid") or "")
    knowledge_id = str(defaults.get("knowledgeid") or query.get("knowledgeid") or "")
    cpi = str(defaults.get("cpi") or query.get("cpi") or "")
    ktoken = str(defaults.get("ktoken") or "")

    works: list[dict] = []
    attachments: list[dict] = []
    raw_atts = marg.get("attachments")
    if not isinstance(raw_atts, list):
        raw_atts = []

    for att in raw_atts:
        if not isinstance(att, dict):
            continue
        prop = att.get("property")
        if not isinstance(prop, dict):
            prop = {}
        att_type = str(att.get("type") or prop.get("module") or "")
        if att_type == "workid" or prop.get("module") == "work":
            work_id = str(prop.get("workid") or "")
            if not work_id:
                continue
            job_id = str(att.get("jobid") or prop.get("jobid") or "")
            origin_job_id = str(prop.get("_jobid") or job_id)
            work_type = str(prop.get("worktype") or "")
            enc = str(att.get("enc") or "")
            work_url = update_query(
                "https://mooc1.chaoxing.com/mooc-ans/api/work",
                api="1",
                workId=work_id,
                jobid=job_id,
                originJobId=origin_job_id,
                needRedirect="true",
                skipHeader="true",
                knowledgeid=knowledge_id,
                ktoken=ktoken,
                cpi=cpi,
                ut="s",
                clazzId=class_id,
                type="b" if work_type == "workB" else "",
                enc=enc,
                utenc="",
                mooc2="1",
                courseid=course_id,
            )
            works.append(
                {
                    "work_id": work_id,
                    "job_id": job_id,
                    "title": str(prop.get("title") or "").strip(),
                    "work_type": work_type,
                    "url": work_url,
                }
            )
        else:
            oid = str(prop.get("objectid") or att.get("objectId") or "")
            if oid:
                attachments.append(
                    {
                        "type": att_type,
                        "name": str(prop.get("name") or prop.get("title") or "").strip(),
                        "object_id": oid,
                        "job_id": str(att.get("jobid") or prop.get("jobid") or ""),
                        "size": str(prop.get("size") or ""),
                        "file_type": str(prop.get("type") or att_type or "").lstrip("."),
                    }
                )

    return {
        "has_marg": True,
        "defaults": defaults,
        "works": works,
        "attachments": attachments,
        "text_content": text_content,
        "images": images,
    }
