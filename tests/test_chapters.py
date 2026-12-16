import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from chaoxing_mcp.errors import ChaoxingError
from chaoxing_mcp.parsers.chapters import (
    extract_marg,
    parse_card_count,
    parse_chapter_cards,
    parse_chapters,
)
from chaoxing_mcp.parsers.quizzes import parse_quiz_page

MOOC2_CHAPTERS_URL = (
    "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse"
    "?courseid=1&clazzid=2&cpi=3&ut=s"
)
LEGACY_CHAPTERS_URL = (
    "https://mooc1.chaoxing.com/mooc-ans/mycourse/studentcourse"
    "?courseId=1&clazzid=2&cpi=3&enc=abc"
)


def courses_response():
    return httpx.Response(
        200,
        json={
            "channelList": [
                {
                    "content": {
                        "id": 2,
                        "cpi": 3,
                        "course": {"data": [{"id": 1, "name": "中国近现代史纲要"}]},
                    }
                }
            ]
        },
    )


def mooc2_chapters_html():
    return """
    <div class="chapter_unit">
      <div class="chapter_item">
        <div class="catalog_title chapter_Thats_bnt">
          <div class="catalog_num"><span><i><em>1</em></i></span></div>
          <div class="catalog_name"><a class="clicktitle"><span title="导言">导言</span></a></div>
        </div>
      </div>
      <div class="catalog_level">
        <ul>
          <li>
            <div class="chapter_item" id="cur101" title="学习目的">
              <div class="catalog_name"><a class="clicktitle"><span class="catalog_sbar">1.1</span>学习目的</a></div>
              <div class="catalog_task"><span class="bntHoverTips">已完成</span></div>
            </div>
          </li>
          <li>
            <div class="chapter_item" id="cur102" title="测验">
              <div class="catalog_name"><a class="clicktitle"><span class="catalog_sbar">1.2</span>测验</a></div>
              <div class="catalog_task"><span class="orangeNew">1</span></div>
            </div>
          </li>
        </ul>
      </div>
    </div>
    """


def legacy_chapters_html():
    return """
    <div class="units">
      <h2 class="levelfirst">
        <a title="导言"><span class="chapterNumber">第1章</span>导言</a>
      </h2>
      <div class="leveltwo">
        <h3>
          <a href="/mooc-ans/mycourse/studentstudy?chapterId=102&amp;courseId=1&amp;clazzid=2&amp;enc=abc">
            <span class="chapterNumber">1.2</span>
            <span class="articlename" title="测验">测验</span>
            <span class="icon"><em class="openlock"></em></span>
          </a>
        </h3>
      </div>
    </div>
    """


def graded_quiz_html(with_font_face: bool = False):
    style = (
        "<style>@font-face{font-family:'font-cxsecret';src:url('data:font/ttf;base64,AAA');}</style>"
        if with_font_face
        else ""
    )
    return f"""<html><head><title>查看已批阅作业</title>{style}</head><body>
    <div class="ceyan_name">
      <h3>导言测验</h3>
      <p><span>题量: 2</span><span>满分: 100.0</span></p>
    </div>
    <div class="TiMu newTiMu" data="9001" id="question9001">
      <div class="Zy_TItle">
        <i>1</i>
        <div class="font-cxsecret qtContent">
          <span class="newZy_TItle">【单选题】</span>
          <p>中国近现代史，是指（）年以来的中国历史。</p>
        </div>
      </div>
      <ul class="Zy_ulTop">
        <li><i>A、</i><a><p>1840</p></a></li>
        <li><i>B、</i><a><p>1919</p></a></li>
      </ul>
      <div class="newAnswerBx">
        <div class="myAnswer"><span class="answerFont">我的答案：</span><div class="answerCon">A</div></div>
        <div class="answerScore"><span class="marking_dui"></span><span class="scoreNum">50.0</span>分</div>
        <div class="correctAnswer"><span class="answerFont">正确答案：</span><div class="answerCon">A</div></div>
      </div>
    </div>
    <div class="TiMu newTiMu" data="9002" id="question9002">
      <div class="Zy_TItle">
        <i>2</i>
        <div class="font-cxsecret qtContent">
          <span class="newZy_TItle">【多选题】</span>
          <p>近代中国社会的主要矛盾包括<img src="/ananas/img/sample.png"></p>
        </div>
      </div>
      <ul class="Zy_ulTop">
        <li><i>A、</i><a>帝国主义和中华民族的矛盾</a></li>
        <li><i>B、</i><a>封建主义和人民大众的矛盾</a></li>
      </ul>
      <div class="newAnswerBx">
        <div class="myAnswer"><span class="answerFont">我的答案：</span><div class="answerCon">A</div></div>
        <div class="answerScore"><span class="marking_cuo"></span><span class="scoreNum">0.0</span>分</div>
        <div class="correctAnswer"><span class="answerFont">正确答案：</span><div class="answerCon">AB</div></div>
        <div class="analysis">答案解析：近代中国半殖民地半封建社会的两大主要矛盾。</div>
      </div>
    </div>
    </body></html>"""


def test_parse_chapters_mooc2_and_legacy():
    v2 = parse_chapters(mooc2_chapters_html(), MOOC2_CHAPTERS_URL)
    assert v2["recognized"] and len(v2["chapters"]) == 2
    assert v2["chapters"][0]["chapter_id"] == "101"
    assert v2["chapters"][0]["unit_title"] == "导言"
    assert v2["chapters"][0]["status"] == "已完成"
    assert v2["chapters"][1]["status"] == "未完成任务点(1)"

    v1 = parse_chapters(legacy_chapters_html(), LEGACY_CHAPTERS_URL)
    assert v1["recognized"] and len(v1["chapters"]) == 1
    assert v1["chapters"][0]["chapter_id"] == "102"
    assert v1["chapters"][0]["unit_number"] == "第1章"
    assert v1["chapters"][0]["status"] == "已完成"

    assert not parse_chapters("<div>empty</div>", MOOC2_CHAPTERS_URL)["recognized"]


def test_parse_card_count_variants():
    assert parse_card_count('<input type="hidden" id="cardcount" value="2">') == 2
    assert parse_card_count('<input type="hidden" id="cardcount" value="0">') == 0
    assert (
        parse_card_count(
            '<li onclick="changeDisplayContent(1)">1</li><li onclick="changeDisplayContent(2)">2</li>'
        )
        == 2
    )
    assert parse_card_count('<input type="hidden" id="chapterId" value="101">') == 0
    assert parse_card_count("<div>unrelated</div>") is None


def test_extract_marg_handles_braces_in_strings_and_work_url():
    payload = {
        "defaults": {
            "courseid": 1,
            "clazzId": 2,
            "knowledgeid": 102,
            "cpi": 3,
            "ktoken": "tok123",
        },
        "attachments": [
            {
                "type": "workid",
                "jobid": "work-w1",
                "enc": "enc-w1",
                "property": {
                    "module": "work",
                    "workid": "w1",
                    "title": "测验 {含花括号}; 标题",
                    "worktype": "workB",
                    "_jobid": "work-w1",
                },
            },
            {
                "type": "document",
                "property": {"name": "讲义.pdf", "objectid": "obj999"},
            },
        ],
    }
    html = f"<script>mArg = {json.dumps(payload, ensure_ascii=False)};</script>"
    assert extract_marg(html)["defaults"]["ktoken"] == "tok123"

    parsed = parse_chapter_cards(
        html,
        "https://mooc1.chaoxing.com/knowledge/cards?courseid=1&clazzid=2&knowledgeid=102&num=0",
    )
    assert parsed["has_marg"]
    assert len(parsed["works"]) == 1
    assert len(parsed["attachments"]) == 1
    assert parsed["attachments"][0]["object_id"] == "obj999"

    work = parsed["works"][0]
    assert work["title"] == "测验 {含花括号}; 标题"
    query = parse_qs(urlsplit(work["url"]).query)
    assert query["workId"] == ["w1"]
    assert query["type"] == ["b"]
    assert query["ktoken"] == ["tok123"]
    assert query["mooc2"] == ["1"]


def test_parse_quiz_page_graded_unsubmitted_mooc2_and_errors():
    graded = parse_quiz_page(
        graded_quiz_html(with_font_face=False),
        "https://mooc1.chaoxing.com/mooc-ans/work/selectWorkQuestionYiPiYue?workId=1",
    )
    assert graded["recognized"]
    assert graded["status"] == "graded"
    assert graded["title"] == "导言测验"
    assert graded["full_score"] == "100.0"
    assert graded["font_obfuscated"] is False
    assert len(graded["questions"]) == 2
    q1, q2 = graded["questions"]
    assert q1["type"] == "单选题"
    assert q1["options"] == [
        {"label": "A", "text": "1840"},
        {"label": "B", "text": "1919"},
    ]
    assert q1["result"] == "correct" and q1["score"] == "50.0"
    assert q2["result"] == "wrong" and q2["correct_answer"] == "AB"
    assert "两大主要矛盾" in q2["analysis"]
    assert q2["images"] == ["https://mooc1.chaoxing.com/ananas/img/sample.png"]

    obf = parse_quiz_page(
        graded_quiz_html(with_font_face=True),
        "https://mooc1.chaoxing.com/mooc-ans/work/selectWorkQuestionYiPiYue?workId=1",
    )
    assert obf["font_obfuscated"] is True and obf["warnings"]

    unsub_html = """<form id="form1"><div class="TiMu" data="8001">
      <input type="hidden" name="answertype8001" value="3">
      <div class="Zy_TItle"><i>1</i><div>五四运动发生在1919年。</div></div>
      <ul class="Zy_ulBottom"><li><label><input type="radio" value="true">对</label></li>
      <li><label><input type="radio" value="false">错</label></li></ul>
    </div></form>"""
    unsub = parse_quiz_page(
        unsub_html,
        "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=2",
    )
    assert unsub["recognized"] and unsub["status"] == "unsubmitted"
    assert unsub["questions"][0]["type"] == "判断题"
    assert len(unsub["questions"][0]["options"]) == 2

    mooc2_html = """<div class="mark_table"><h2 class="mark_title">单元测验</h2>
      <div class="questionLi" data="7001">
        <h3 class="mark_name">1. <span class="colorShallow">(单选题, 10分)</span>辛亥革命爆发于哪一年？</h3>
        <ul class="mark_letter"><li>A. 1911</li><li>B. 1912</li></ul>
        <div class="mark_answer">
          <div class="mark_key"><span>我的答案：A</span><span>正确答案：A</span></div>
          <span class="marking_dui"></span>
          <span class="mark_score"><em>10</em></span>
        </div>
      </div></div>"""
    m2 = parse_quiz_page(
        mooc2_html,
        "https://mooc1.chaoxing.com/mooc2/work/view?workId=3",
    )
    assert m2["recognized"] and len(m2["questions"]) == 1
    assert m2["questions"][0]["type"] == "单选题"
    assert m2["questions"][0]["correct_answer"] == "A"

    err_html = '<div class="main_right"><p class="font_top">没有此页面访问权限[3004]</p></div>'
    err = parse_quiz_page(err_html, "https://mooc1.chaoxing.com/mooc-ans/api/work")
    assert not err["recognized"] and "3004" in err["error"]


@pytest.mark.anyio
async def test_client_list_chapters_fallback_to_legacy(make_client):
    def handler(r):
        assert r.method == "GET"
        if "backclazzdata" in r.url.path:
            return courses_response()
        if "mooc2-ans/mycourse/studentcourse" in r.url.path:
            return httpx.Response(404)
        return httpx.Response(200, text=legacy_chapters_html())

    result = await make_client(handler).list_course_chapters("1", "2")
    assert result["course_name"] == "中国近现代史纲要"
    assert result["chapter_count"] == 1
    assert result["chapters"][0]["chapter_id"] == "102"


@pytest.mark.anyio
async def test_client_multi_card_and_course_quizzes(make_client):
    requested_cards = []

    def handler(r):
        assert r.method == "GET"
        if "backclazzdata" in r.url.path:
            return courses_response()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=mooc2_chapters_html())
        if "studentstudyAjax" in r.url.path:
            cid = r.url.params["chapterId"]
            count = "0" if cid == "101" else "2"
            return httpx.Response(
                200, text=f'<input type="hidden" id="cardcount" value="{count}">'
            )
        if "/knowledge/cards" in r.url.path:
            cid = r.url.params["knowledgeid"]
            num = r.url.params["num"]
            requested_cards.append((cid, num))
            if num == "0":
                return httpx.Response(
                    200,
                    text='<script>mArg = {"defaults":{"courseid":1,"clazzId":2,"knowledgeid":102,"cpi":3,"ktoken":"k"},"attachments":[{"type":"video"}]};</script>',
                )
            return httpx.Response(
                200,
                text='<script>mArg = {"defaults":{"courseid":1,"clazzId":2,"knowledgeid":102,"cpi":3,"ktoken":"k"},"attachments":[{"type":"workid","jobid":"j1","enc":"e1","property":{"module":"work","workid":"w1","title":"导言测验","worktype":"workA"}}]};</script>',
            )
        if "/api/work" in r.url.path:
            return httpx.Response(200, text=graded_quiz_html())
        raise AssertionError(f"unexpected url: {r.url}")

    client = make_client(handler)
    res = await client.get_course_quizzes("1", "2")
    assert res["complete"] is True
    assert res["total_chapters"] == 2
    assert res["chapters_scanned"] == 2
    assert res["quiz_count"] == 1
    assert res["question_count"] == 2
    assert requested_cards == [("102", "0"), ("102", "1")]
    assert res["quizzes"][0]["card_index"] == 1
    assert res["quizzes"][0]["chapter_number"] == "1.2"


@pytest.mark.anyio
async def test_client_course_quizzes_keyword_limit_and_partial_error(make_client):
    def handler(r):
        if "backclazzdata" in r.url.path:
            return courses_response()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=mooc2_chapters_html())
        if "studentstudyAjax" in r.url.path:
            return httpx.Response(500)
        if "/knowledge/cards" in r.url.path:
            return httpx.Response(
                200,
                text='<script>mArg = {"defaults":{"courseid":1,"clazzId":2,"knowledgeid":102,"cpi":3,"ktoken":"k"},"attachments":[{"type":"workid","jobid":"j1","enc":"e1","property":{"module":"work","workid":"w1","title":"导言测验"}}]};</script>',
            )
        if "/api/work" in r.url.path:
            return httpx.Response(
                200,
                text='<div class="main_right"><p class="font_top">无权限[3004]</p></div>',
            )
        return httpx.Response(404)

    client = make_client(handler)
    limited = await client.get_course_quizzes("1", "2", max_chapters=1)
    assert limited["complete"] is False
    assert limited["chapter_limit_reached"] is True

    filtered = await client.get_course_quizzes("1", "2", keyword="测验")
    assert filtered["matched_chapters"] == 1
    assert filtered["complete"] is False
    assert filtered["errors"] and "3004" in filtered["errors"][0]["error"]
    assert filtered["warnings"]


@pytest.mark.anyio
async def test_client_course_quizzes_chapter_ids_and_auth_fail_fast(make_client):
    seen_chapters = []

    def handler(r):
        if "backclazzdata" in r.url.path:
            return courses_response()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=mooc2_chapters_html())
        if "studentstudyAjax" in r.url.path:
            cid = r.url.params["chapterId"]
            seen_chapters.append(cid)
            if cid == "101":
                return httpx.Response(403)
            return httpx.Response(200, text='<input type="hidden" id="cardcount" value="1">')
        return httpx.Response(404)

    client = make_client(handler)
    stopped = await client.get_course_quizzes("1", "2")
    assert stopped["complete"] is False
    assert stopped["stopped_early"] is True
    assert stopped["chapters_scanned"] == 1
    assert seen_chapters == ["101"]

    selected = await client.get_course_quizzes("1", "2", chapter_ids=["102", "999"])
    assert selected["matched_chapters"] == 1
    assert any("999" in w for w in selected["warnings"])


@pytest.mark.anyio
async def test_chapter_bad_input_makes_no_requests(make_client):
    client = make_client(lambda _: pytest.fail("unexpected request"))
    with pytest.raises(ChaoxingError):
        await client.list_course_chapters("bad-id")
    with pytest.raises(ChaoxingError):
        await client.get_chapter_quizzes("1", "not-a-chapter")
    with pytest.raises(ChaoxingError):
        await client.get_course_quizzes("1", max_chapters=0)
    with pytest.raises(ChaoxingError):
        await client.get_course_quizzes("1", max_chapters=301)
    with pytest.raises(ChaoxingError):
        await client.get_course_quizzes("1", chapter_ids=[])
    with pytest.raises(ChaoxingError):
        await client.get_course_quizzes("1", chapter_ids=["abc"])


def test_legacy_multiline_answers_and_tf_icons():
    html = """<div class="ceyan_name"><h3>综合练习</h3></div>
    <div class="TiMu" data="501">
      <div class="Zy_TItle"><i>1</i><div>【简答题】简述历史意义。</div></div>
      <div class="Py_answer">
        我的答案：第一点意义\n第二点意义
        正确答案：标准第一点\n标准第二点
        <span class="marking_bandui"></span>
      </div>
    </div>
    <div class="TiMu" data="502">
      <div class="Zy_TItle"><i>2</i><div>【判断题】地球是圆的。</div></div>
      <div class="newAnswerBx">
        <div class="myAnswer"><i class="ri"></i></div>
        <div class="correctAnswer"><i class="wr"></i></div>
        <span class="marking_cuo"></span>
      </div>
    </div>"""
    parsed = parse_quiz_page(html, "https://mooc1.chaoxing.com/mooc-ans/api/work")
    assert parsed["recognized"]
    q1, q2 = parsed["questions"]
    assert q1["my_answer"] == "第一点意义\n第二点意义"
    assert q1["correct_answer"] == "标准第一点\n标准第二点"
    assert q1["result"] == "partial"
    assert q2["my_answer"] == "对"
    assert q2["correct_answer"] == "错"


@pytest.mark.anyio
async def test_card_probing_when_ajax_fails_and_chapter_content_and_files(make_client):
    seen_cards = []

    def handler(r):
        if "backclazzdata" in r.url.path:
            return courses_response()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=mooc2_chapters_html())
        if "studentstudyAjax" in r.url.path:
            return httpx.Response(500)
        if "/knowledge/cards" in r.url.path:
            cid = r.url.params["knowledgeid"]
            num = r.url.params["num"]
            seen_cards.append((cid, num))
            if num == "0":
                return httpx.Response(
                    200,
                    text='<div class="ans-cc"><p>本章学习导读</p><img src="/img/fig1.png"></div>'
                    '<script>mArg = {"defaults":{"courseid":1,"clazzId":2,"knowledgeid":102,"cpi":3,"ktoken":"k"},'
                    '"attachments":[{"type":"document","jobid":"jdoc","property":{"name":"讲义.pdf","objectid":"objpdf1","size":"1.2MB","type":".pdf"}}]};</script>',
                )
            if num == "1":
                return httpx.Response(
                    200,
                    text='<script>mArg = {"defaults":{"courseid":1,"clazzId":2,"knowledgeid":102,"cpi":3,"ktoken":"k"},'
                    '"attachments":[{"type":"workid","jobid":"jw1","enc":"e1","property":{"module":"work","workid":"w1","title":"第2张卡片测验"}}]};</script>',
                )
            return httpx.Response(200, text="<div>empty card</div>")
        if "/api/work" in r.url.path:
            return httpx.Response(200, text=graded_quiz_html())
        if "ueditorupload/read" in r.url.path:
            return httpx.Response(200, content=b"%PDF-chapter", headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    client = make_client(handler)
    quizzes = await client.get_chapter_quizzes("1", "102", "2")
    assert quizzes["quiz_count"] == 1
    assert quizzes["quizzes"][0]["card_index"] == 1
    assert seen_cards == [("102", "0"), ("102", "1"), ("102", "2")]

    content = await client.get_chapter_content("1", "102", "2")
    assert content["attachment_count"] == 1
    att = content["attachments"][0]
    assert att["downloadable"] is True and att["filename"] == "讲义.pdf"
    assert content["text_sections"][0]["text"] == "本章学习导读"
    assert content["text_sections"][0]["images"][0]["resource_id"]
    assert content["quizzes"][0]["title"] == "第2张卡片测验"

    ch_files = await client.find_course_chapter_files("1", "2", keyword=".pdf", chapter_ids=["102"])
    assert ch_files["matched_files"] == 1
    rid = ch_files["files"][0]["resource_id"]
    dl = await client.download(rid, preserve_structure=True)
    assert "中国近现代史纲要" in dl["path"]
    assert "1.2 测验" in dl["path"]
