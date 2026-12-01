"""Read-only parsers for Chaoxing course chapters, study cards, and quiz pages."""

import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from .materials import update_query

ANSWER_TYPE_NAMES = {
    "0": "单选题",
    "1": "多选题",
    "2": "填空题",
    "3": "判断题",
    "4": "简答题",
    "5": "名词解释",
    "6": "论述题",
    "7": "计算题",
    "8": "其他",
    "9": "分录题",
    "10": "资料题",
    "11": "连线题",
    "14": "完形填空",
    "15": "阅读理解",
}


def _clean_text(node: Tag | None) -> str:
    """Extract readable text while keeping paragraph breaks tidy."""
    if node is None:
        return ""
    raw = node.get_text("\n", strip=True)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw.splitlines()]
    return "\n".join(line for line in lines if line)


def _strip_brackets(text: str) -> str:
    text = text.strip()
    if text.startswith("【") and text.endswith("】"):
        return text[1:-1].strip()
    if text.startswith("(") and text.endswith(")"):
        return text[1:-1].strip()
    if text.startswith("（") and text.endswith("）"):
        return text[1:-1].strip()
    return text


def _extract_images(nodes: list[Tag], base_url: str) -> list[str]:
    images: list[str] = []
    seen: set[str] = set()
    for node in nodes:
        for img in node.select("img[src]"):
            src = str(img.get("src") or "").strip()
            if not src or src.startswith("data:"):
                continue
            url = urljoin(base_url, src)
            if url not in seen:
                seen.add(url)
                images.append(url)
    return images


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

    # Format 1: newer mooc2-ans chapter catalog (.chapter_unit -> .chapter_item[id^=cur])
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

    # Format 2: legacy mooc-ans course page (.units -> .leveltwo/.levelthree)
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
    """Extract work/quiz entries and attachment metadata from a /knowledge/cards page."""
    marg = extract_marg(html)
    if not marg:
        return {"has_marg": False, "defaults": {}, "works": [], "attachments": []}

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
                    }
                )

    return {
        "has_marg": True,
        "defaults": defaults,
        "works": works,
        "attachments": attachments,
    }


def _detect_font_obfuscation(soup: BeautifulSoup) -> bool:
    for style in soup.select("style"):
        css = style.get_text()
        if "@font-face" in css and (
            "font-cxsecret" in css or "ttf;base64" in css or "woff;base64" in css
        ):
            return True
    return False


def _detect_quiz_status(url: str, soup: BeautifulSoup) -> str:
    path = urlsplit(url).path.lower()
    if "yipiyue" in path:
        return "graded"
    if "dohomework" in path:
        return "unsubmitted"
    if "selectworkquestion" in path:
        return "submitted"
    if soup.select_one(".newAnswerBx, .Py_answer, .mark_answer"):
        return "graded"
    if soup.select_one(
        'form#form1 input[type="radio"], form#form1 input[type="checkbox"], #submitTest'
    ):
        return "unsubmitted"
    return "unknown"


def _extract_answer_text(container: Tag | None) -> str:
    if container is None:
        return ""
    parts = [_clean_text(c) for c in container.select(".answerCon")]
    parts = [p for p in parts if p]
    if parts:
        return "\n".join(parts)
    text = _clean_text(container)
    text = re.sub(r"^(?:我的答案|正确答案|参考答案|答案解析)[：:]\s*", "", text)
    return text.strip()


def _parse_timu_question(tm: Tag, seq: int, base_url: str) -> dict:
    """Parse a `.TiMu` question block (graded or unsubmitted)."""
    qid = str(tm.get("data") or "").strip()
    if not qid:
        el_id = str(tm.get("id") or "")
        m_id = re.match(r"question(\d+)", el_id)
        if m_id:
            qid = m_id.group(1)

    title_box = tm.select_one(".Zy_TItle")
    idx_el = title_box.select_one("i") if title_box else None
    index = idx_el.get_text(strip=True).rstrip(".、") if idx_el else str(seq)
    if not index:
        index = str(seq)

    content_el = (
        title_box.select_one(".qtContent, .fontLabel, div") if title_box else None
    )
    qtype = ""
    stem = ""
    if content_el is not None:
        type_el = content_el.select_one(".newZy_TItle, .colorShallow")
        if type_el is not None:
            qtype = _strip_brackets(type_el.get_text(" ", strip=True))
        # Build stem excluding the type tag text.
        clone = BeautifulSoup(str(content_el), "html.parser")
        for tag in clone.select(".newZy_TItle, .colorShallow"):
            tag.decompose()
        stem = _clean_text(clone)
    elif title_box is not None:
        stem = _clean_text(title_box)

    if not qtype and stem:
        m_type = re.match(r"^(?:【([^】]+)】|（([^）]+)）|\(([^)]+)\))\s*", stem)
        if m_type:
            qtype = next(g for g in m_type.groups() if g).strip()
            stem = stem[m_type.end() :].strip()

    if not qtype:
        ans_type_inp = tm.select_one('input[name^="answertype"]')
        if ans_type_inp:
            qtype = ANSWER_TYPE_NAMES.get(str(ans_type_inp.get("value", "")), "")

    # Parse options
    options: list[dict] = []
    opt_nodes = tm.select("ul.Zy_ulTop > li")
    if not opt_nodes:
        opt_nodes = tm.select("ul.Zy_ulBottom > li")
    for li in opt_nodes:
        label = ""
        text = ""
        i_el = li.select_one("i")
        a_el = li.select_one("a")
        label_el = li.select_one("label")
        if i_el is not None:
            label = i_el.get_text(" ", strip=True).strip("、.：:()（） ")
        elif label_el is not None:
            label = label_el.get_text(" ", strip=True).strip("、.：:()（） ")
        if a_el is not None:
            text = _clean_text(a_el)
        else:
            clone_li = BeautifulSoup(str(li), "html.parser")
            for sub in clone_li.select("i, input"):
                sub.decompose()
            text = _clean_text(clone_li)
            if label and text.startswith(label):
                text = text[len(label) :].lstrip("、.：: \t")
        if label or text:
            options.append({"label": label, "text": text})

    img_scopes = [n for n in (content_el, *opt_nodes) if n is not None]
    images = _extract_images(img_scopes, base_url)

    # Parse answers, score, correctness, analysis
    my_answer = ""
    correct_answer = ""
    result = ""
    score = ""
    analysis = ""

    ans_box = tm.select_one(".newAnswerBx")
    if ans_box is not None:
        my_answer = _extract_answer_text(ans_box.select_one(".myAnswer"))
        correct_answer = _extract_answer_text(ans_box.select_one(".correctAnswer"))
        if ans_box.select_one(".marking_dui"):
            result = "correct"
        elif ans_box.select_one(".marking_cuo"):
            result = "wrong"
        elif ans_box.select_one(".marking_bandui"):
            result = "partial"
        score_el = ans_box.select_one(".scoreNum")
        if score_el:
            score = score_el.get_text(strip=True)
        analysis_el = ans_box.select_one(".analysis, .answerAnalysis, .Py_tk")
        if analysis_el:
            analysis = _extract_answer_text(analysis_el)
    else:
        py_box = tm.select_one(".Py_answer")
        if py_box is not None:
            py_text = _clean_text(py_box)
            m_my = re.search(r"我的答案[：:]\s*([^\n]+)", py_text)
            if m_my:
                my_answer = m_my.group(1).strip()
            m_cor = re.search(r"正确答案[：:]\s*([^\n]+)", py_text)
            if m_cor:
                correct_answer = m_cor.group(1).strip()
            if py_box.select_one(".dui, .marking_dui"):
                result = "correct"
            elif py_box.select_one(".cuo, .marking_cuo"):
                result = "wrong"
            elif py_box.select_one(".bandui, .marking_bandui"):
                result = "partial"
            analysis_el = py_box.select_one(".Py_tk, .analysis")
            if analysis_el:
                analysis = _extract_answer_text(analysis_el)

    return {
        "index": index,
        "question_id": qid,
        "type": qtype,
        "stem": stem,
        "options": options,
        "images": images,
        "my_answer": my_answer,
        "correct_answer": correct_answer,
        "result": result,
        "score": score,
        "analysis": analysis,
    }


def _parse_mooc2_question(node: Tag, seq: int, base_url: str) -> dict:
    """Parse a newer mooc2 `.questionLi` block."""
    qid = str(node.get("data") or "").strip()
    if not qid:
        el_id = str(node.get("id") or "")
        m_id = re.search(r"(\d+)$", el_id)
        if m_id:
            qid = m_id.group(1)

    header = node.select_one("h3.mark_name, .mark_name")
    index = str(seq)
    qtype = ""
    stem = ""
    if header is not None:
        raw_head = _clean_text(header)
        m_idx = re.match(r"^(\d+)[.、\s]+", raw_head)
        if m_idx:
            index = m_idx.group(1)
        type_el = header.select_one(".colorShallow")
        if type_el is not None:
            raw_type = type_el.get_text(" ", strip=True)
            m_qt = re.search(r"([^(（,，\s]+题)", raw_type)
            qtype = m_qt.group(1) if m_qt else _strip_brackets(raw_type)
        clone = BeautifulSoup(str(header), "html.parser")
        for tag in clone.select(".colorShallow"):
            tag.decompose()
        stem = _clean_text(clone)
        stem = re.sub(r"^\d+[.、\s]+", "", stem).strip()

    options: list[dict] = []
    opt_nodes = node.select("ul.mark_letter > li, ul.qtDetail > li")
    for li in opt_nodes:
        txt = _clean_text(li)
        m_opt = re.match(r"^([A-Za-z])[.、:：\s]+(.*)$", txt, re.S)
        if m_opt:
            options.append({"label": m_opt.group(1), "text": m_opt.group(2).strip()})
        elif txt:
            options.append({"label": "", "text": txt})

    img_scopes = [n for n in (header, *opt_nodes) if n is not None]
    images = _extract_images(img_scopes, base_url)

    my_answer = ""
    correct_answer = ""
    result = ""
    score = ""
    analysis = ""
    ans_box = node.select_one(".mark_answer")
    if ans_box is not None:
        for span in ans_box.select(".mark_key > span, .colorDeep, .colorGreen"):
            t = _clean_text(span)
            if t.startswith("我的答案"):
                my_answer = re.sub(r"^我的答案[：:]\s*", "", t).strip()
            elif t.startswith(("正确答案", "参考答案")):
                correct_answer = re.sub(r"^(?:正确|参考)答案[：:]\s*", "", t).strip()
        if ans_box.select_one(".marking_dui"):
            result = "correct"
        elif ans_box.select_one(".marking_cuo"):
            result = "wrong"
        elif ans_box.select_one(".marking_bandui"):
            result = "partial"
        score_el = ans_box.select_one(".mark_score em, .scoreNum")
        if score_el:
            score = score_el.get_text(strip=True)
        analysis_el = ans_box.select_one(".analysis, .mark_analysis")
        if analysis_el:
            analysis = _extract_answer_text(analysis_el)

    return {
        "index": index,
        "question_id": qid,
        "type": qtype,
        "stem": stem,
        "options": options,
        "images": images,
        "my_answer": my_answer,
        "correct_answer": correct_answer,
        "result": result,
        "score": score,
        "analysis": analysis,
    }


def parse_quiz_page(html: str, url: str) -> dict:
    """Parse questions, options, and grading details from a Chaoxing quiz HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    warnings: list[str] = []

    err_node = soup.select_one(".main_right .font_top")
    if err_node is not None and not soup.select(".TiMu, .questionLi"):
        return {
            "recognized": False,
            "error": err_node.get_text(" ", strip=True),
            "title": "",
            "status": "error",
            "full_score": "",
            "font_obfuscated": False,
            "questions": [],
            "warnings": warnings,
        }

    font_obfuscated = _detect_font_obfuscation(soup)
    if font_obfuscated:
        warnings.append(
            "该测验页面包含 @font-face 字体映射（font-cxsecret），部分文字可能存在字体混淆。"
        )

    title_el = soup.select_one(".ceyan_name h3, .mark_title, h2.mark_title")
    title = (
        title_el.get_text(" ", strip=True)
        if title_el
        else (soup.title.get_text(strip=True) if soup.title else "")
    )

    header_box = soup.select_one(".ceyan_name, .infoHead")
    full_score = ""
    if header_box is not None:
        m_score = re.search(r"满分[：:]\s*([0-9.]+)", header_box.get_text(" ", strip=True))
        if m_score:
            full_score = m_score.group(1)

    status = _detect_quiz_status(url, soup)

    questions: list[dict] = []
    timus = soup.select(".TiMu")
    if timus:
        for seq, tm in enumerate(timus, 1):
            questions.append(_parse_timu_question(tm, seq, url))
    else:
        qlis = soup.select(".questionLi")
        for seq, node in enumerate(qlis, 1):
            questions.append(_parse_mooc2_question(node, seq, url))

    recognized = bool(
        questions
        or soup.select_one(".ceyan_name, .mark_table, #submitTest, form#form1")
    )

    return {
        "recognized": recognized,
        "error": "",
        "title": title,
        "status": status,
        "full_score": full_score,
        "font_obfuscated": font_obfuscated,
        "questions": questions,
        "warnings": warnings,
    }
