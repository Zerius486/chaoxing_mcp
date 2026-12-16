"""Read-only parsers for Chaoxing quiz/work/exam question pages."""

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from ..font_decoder import FontDecoder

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
    text = re.sub(r"^(?:我的答案|正确答案|参考答案|答案解析)[：:]\s*", "", text).strip()
    if text:
        return text
    if container.select_one(".ri, .icon-dui, .marking_dui"):
        return "对"
    if container.select_one(".wr, .icon-cuo, .marking_cuo"):
        return "错"
    return ""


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
            m_my = re.search(
                r"我的答案[：:]\s*(.*?)(?=\s*(?:正确答案[：:]|参考答案[：:]|答案解析[：:]|得分[：:])|\Z)",
                py_text,
                re.S,
            )
            if m_my:
                my_answer = m_my.group(1).strip()
            m_cor = re.search(
                r"(?:正确|参考)答案[：:]\s*(.*?)(?=\s*(?:我的答案[：:]|答案解析[：:]|得分[：:])|\Z)",
                py_text,
                re.S,
            )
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
    qid = str(node.get("data") or node.get("data-id") or "").strip()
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
        stem_node = node.select_one(".mark_item")
        if stem_node is not None and header.select_one(".mark_item") is None and len(_clean_text(header)) < 30:
            stem = _clean_text(stem_node)
        else:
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

    img_scopes = [n for n in (header, node.select_one(".mark_item"), *opt_nodes) if n is not None]
    images = _extract_images(img_scopes, base_url)

    my_answer = ""
    correct_answer = ""
    result = ""
    score = ""
    analysis = ""
    ans_box = node.select_one(".mark_answer, .py_answer")
    if ans_box is not None:
        for span in ans_box.select(".mark_key > span, .colorDeep, .colorGreen"):
            t = _clean_text(span)
            if t.startswith("我的答案"):
                val = re.sub(r"^我的答案[：:]\s*", "", t).strip()
                if not val:
                    if span.select_one(".ri, .icon-dui, .marking_dui"):
                        val = "对"
                    elif span.select_one(".wr, .icon-cuo, .marking_cuo"):
                        val = "错"
                my_answer = val
            elif t.startswith(("正确答案", "参考答案")):
                val = re.sub(r"^(?:正确|参考)答案[：:]\s*", "", t).strip()
                if not val:
                    if span.select_one(".ri, .icon-dui, .marking_dui"):
                        val = "对"
                    elif span.select_one(".wr, .icon-cuo, .marking_cuo"):
                        val = "错"
                correct_answer = val
        if ans_box.select_one(".marking_dui"):
            result = "correct"
        elif ans_box.select_one(".marking_cuo"):
            result = "wrong"
        elif ans_box.select_one(".marking_bandui"):
            result = "partial"
        score_el = ans_box.select_one(".mark_score em, .scoreNum")
        if score_el:
            score = score_el.get_text(strip=True)
        analysis_el = ans_box.select_one(".analysis, .mark_analysis, .jiexi")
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


def parse_quiz_page(
    html: str, url: str, font_decoder: FontDecoder | None = None
) -> dict:
    """Parse questions, options, and grading details from a Chaoxing quiz/work/exam HTML page."""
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
            "font_decoded": False,
            "font_unmapped_chars": 0,
            "questions": [],
            "warnings": warnings,
        }

    if font_decoder is not None:
        decode_info = font_decoder.decode_soup(soup)
        font_obfuscated = decode_info["font_obfuscated"]
        font_decoded = decode_info["font_decoded"]
        font_unmapped_chars = decode_info["unmapped_chars"]
    else:
        font_obfuscated = _detect_font_obfuscation(soup)
        font_decoded = False
        font_unmapped_chars = -1 if font_obfuscated else 0

    if font_obfuscated and not font_decoded:
        warnings.append(
            "该测验页面包含 @font-face 字体映射（font-cxsecret），部分文字未能离线解码；"
            "可通过 CHAOXING_FONT_TABLE / CHAOXING_FONT_FILE 或运行 chaoxing_mcp font build-table 配置解码表。"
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
        "font_decoded": font_decoded,
        "font_unmapped_chars": font_unmapped_chars,
        "questions": questions,
        "warnings": warnings,
    }
