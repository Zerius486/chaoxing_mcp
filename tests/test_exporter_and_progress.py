import json
from pathlib import Path

import httpx
import pytest
from anyio import Path as AsyncPath


def _courses_response() -> httpx.Response:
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


def _chapters_html() -> str:
    return """
    <div class="chapter_unit">
      <div class="chapter_item"><div class="catalog_title chapter_Thats_bnt">
        <div class="catalog_num"><span><i><em>1</em></i></span></div>
        <div class="catalog_name"><a class="clicktitle"><span title="导言">导言</span></a></div>
      </div></div>
      <div class="catalog_level"><ul>
        <li><div class="chapter_item" id="cur101" title="第一节">
          <div class="catalog_name"><a class="clicktitle"><span class="catalog_sbar">1.1</span>第一节</a></div>
        </div></li>
        <li><div class="chapter_item" id="cur102" title="测验">
          <div class="catalog_name"><a class="clicktitle"><span class="catalog_sbar">1.2</span>测验</a></div>
        </div></li>
      </ul></div>
    </div>
    """


def _quiz_html() -> str:
    return """<html><head><title>测验</title></head><body>
    <div class="ceyan_name"><h3>导言测验</h3><p><span>满分: 100.0</span></p></div>
    <div class="TiMu" data="9001">
      <div class="Zy_TItle"><i>1</i><div class="qtContent"><span class="newZy_TItle">【单选题】</span><p>中国近现代史，是指（）年以来的中国历史。</p></div></div>
      <ul class="Zy_ulTop"><li><i>A、</i><a>1840</a></li><li><i>B、</i><a>1919</a></li></ul>
      <div class="newAnswerBx"><div class="myAnswer"><div class="answerCon">A</div></div><div class="answerScore"><span class="marking_dui"></span><span class="scoreNum">50.0</span></div><div class="correctAnswer"><div class="answerCon">A</div></div></div>
    </div>
    <div class="TiMu" data="9002">
      <div class="Zy_TItle"><i>2</i><div class="qtContent"><span class="newZy_TItle">【多选题】</span><p>近代中国社会的主要矛盾包括</p></div></div>
      <ul class="Zy_ulTop"><li><i>A、</i><a>帝国主义和中华民族的矛盾</a></li><li><i>B、</i><a>封建主义和人民大众的矛盾</a></li></ul>
      <div class="newAnswerBx"><div class="myAnswer"><div class="answerCon">A</div></div><div class="answerScore"><span class="marking_cuo"></span><span class="scoreNum">0.0</span></div><div class="correctAnswer"><div class="answerCon">AB</div></div><div class="analysis">两大主要矛盾</div></div>
    </div>
    </body></html>"""


def _cards_handler_factory():
    def handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return _courses_response()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=_chapters_html())
        if "studentstudyAjax" in r.url.path:
            return httpx.Response(200, text='<input type="hidden" id="cardcount" value="1">')
        if "/knowledge/cards" in r.url.path:
            cid = r.url.params["knowledgeid"]
            return httpx.Response(
                200,
                text=f'<script>mArg = {{"defaults":{{"courseid":1,"clazzId":2,"knowledgeid":{cid},"cpi":3,"ktoken":"k"}},"attachments":[{{"type":"workid","jobid":"j{cid}","enc":"e1","property":{{"module":"work","workid":"w{cid}","title":"测验{cid}"}}}}]}};</script>',
            )
        if "/api/work" in r.url.path:
            return httpx.Response(200, text=_quiz_html())
        return httpx.Response(404)

    return handler


@pytest.mark.anyio
async def test_course_quizzes_only_wrong_export_pagination_and_progress(make_client):
    client = make_client(_cards_handler_factory())
    events: list[tuple[int, int, str]] = []

    async def on_progress(cur: int, total: int, msg: str) -> None:
        events.append((cur, total, msg))

    # 1. only_wrong=True filters to question 9002 (wrong) only
    wrong_only = await client.get_course_quizzes(
        "1", "2", only_wrong=True, progress=on_progress
    )
    assert len(events) == 2
    assert events[0][0] == 1 and events[1][0] == 2
    assert wrong_only["quiz_count"] == 2
    assert wrong_only["question_count"] == 2
    assert all(
        q["question_id"] == "9002"
        for qz in wrong_only["quizzes"]
        for q in qz["questions"]
    )

    # 2. Pagination (offset & limit)
    page1 = await client.get_course_quizzes("1", "2", offset=0, limit=1)
    assert page1["total_quizzes"] == 2
    assert page1["quiz_count"] == 1
    assert page1["has_more"] is True
    page2 = await client.get_course_quizzes("1", "2", offset=1, limit=1)
    assert page2["quiz_count"] == 1
    assert page2["has_more"] is False

    # 3. Export Markdown & JSON (omits questions inline, auto-renames on second export)
    md1 = await client.get_course_quizzes(
        "1", "2", only_wrong=True, export_format="markdown"
    )
    assert "quizzes" not in md1
    assert md1["export_format"] == "markdown"
    p_md1 = AsyncPath(md1["export_path"])
    assert await p_md1.is_file()
    md_text = await p_md1.read_text(encoding="utf-8")
    assert "近代中国社会的主要矛盾包括" in md_text
    assert "中国近现代史，是指" not in md_text

    md2 = await client.get_course_quizzes(
        "1", "2", only_wrong=True, export_format="markdown"
    )
    assert Path(md2["export_path"]).name != p_md1.name

    js = await client.get_course_quizzes("1", "2", export_format="json")
    p_js = AsyncPath(js["export_path"])
    data = json.loads(await p_js.read_text(encoding="utf-8"))
    assert len(data["quizzes"]) == 2
    assert data["quizzes"][0]["question_count"] == 2
