from datetime import datetime, timedelta, timezone

import httpx
import pytest
from anyio import Path as AsyncPath

from chaoxing_mcp.errors import UNSAFE_OPERATION, ChaoxingAuthError, ChaoxingError
from chaoxing_mcp.parsers.assignments import parse_deadline_iso

CHINA_TZ = timezone(timedelta(hours=8))


def _graded_quiz_html() -> str:
    return """<html><head><title>已批阅</title></head><body>
    <div class="ceyan_name"><h3>测验</h3><p><span>满分: 100.0</span></p></div>
    <div class="TiMu" data="9001">
      <div class="Zy_TItle"><i>1</i><div class="qtContent"><span class="newZy_TItle">【单选题】</span><p>题1</p></div></div>
      <ul class="Zy_ulTop"><li><i>A、</i><a>对</a></li><li><i>B、</i><a>错</a></li></ul>
      <div class="newAnswerBx"><div class="myAnswer"><div class="answerCon">A</div></div><div class="answerScore"><span class="marking_dui"></span></div><div class="correctAnswer"><div class="answerCon">A</div></div></div>
    </div>
    <div class="TiMu" data="9002">
      <div class="Zy_TItle"><i>2</i><div class="qtContent"><span class="newZy_TItle">【多选题】</span><p>题2</p></div></div>
      <ul class="Zy_ulTop"><li><i>A、</i><a>甲</a></li><li><i>B、</i><a>乙</a></li></ul>
      <div class="newAnswerBx"><div class="myAnswer"><div class="answerCon">A</div></div><div class="answerScore"><span class="marking_cuo"></span></div><div class="correctAnswer"><div class="answerCon">AB</div></div></div>
    </div>
    </body></html>"""


def _multi_course_resp():
    return httpx.Response(
        200,
        json={
            "channelList": [
                {
                    "content": {
                        "id": 20,
                        "cpi": 30,
                        "state": 0,
                        "roletype": 3,
                        "course": {"data": [{"id": 10, "name": "操作系统"}]},
                    }
                },
                {
                    "content": {
                        "id": 21,
                        "cpi": 30,
                        "state": 1,
                        "roletype": 3,
                        "course": {"data": [{"id": 11, "name": "已结课程"}]},
                    }
                },
            ]
        },
    )


def _course_menu_html():
    return """
    <input type="hidden" name="workEnc" value="wenc123">
    <input type="hidden" name="examEnc" value="eenc456">
    <a data-url="/mooc2/work/list?courseId=10&amp;classId=20&amp;cpi=30&amp;enc=wenc123">作业</a>
    <a data-url="/mooc2/exam/list?courseId=10&amp;classId=20&amp;cpi=30&amp;enc=eenc456">考试</a>
    <a data-url="/mooc2-ans/course/notice?courseId=10&amp;classId=20&amp;cpi=30">通知</a>
    """


def _work_list_html():
    soon_dt = (datetime.now(CHINA_TZ) + timedelta(days=2)).strftime("%Y-%m-%d %H:%M")
    far_dt = (datetime.now(CHINA_TZ) + timedelta(days=40)).strftime("%Y-%m-%d %H:%M")
    return f"""
    <div class="bottomList"><ul>
      <li onclick="goTask(this)" data="/mooc-ans/work/doHomeWorkNew?courseId=10&amp;workId=501">
        <p class="mark_name">实验一：进程调度</p>
        <span class="status">未交</span>
        <span class="time">截止时间：{soon_dt}</span>
      </li>
      <li onclick="goTask(this)" data="/mooc-ans/work/doHomeWorkNew?courseId=10&amp;workId=502">
        <p class="mark_name">实验二：内存管理</p>
        <span class="status">打回重做</span>
        <span class="time">剩余 3天2小时</span>
      </li>
      <li onclick="goTask(this)" data="/mooc-ans/work/selectWorkQuestionYiPiYue?courseId=10&amp;workId=503">
        <p class="mark_name">第一章课后作业</p>
        <span class="status">已批阅</span>
        <span class="score">95分</span>
        <span class="time">截止时间：{far_dt}</span>
      </li>
      <li onclick="goTask(this)" data="/mooc-ans/work/doHomeWorkNew?courseId=10&amp;workId=504">
        <p class="mark_name">无日期补充练习</p>
        <span class="status">未交</span>
      </li>
    </ul></div>
    """


def _exam_list_html():
    soon_dt = (datetime.now(CHINA_TZ) + timedelta(days=3)).strftime("%Y-%m-%d %H:%M")
    return f"""
    <div class="bottomList"><ul>
      <li>
        <p class="mark_name">期末考试（未开考）</p>
        <span class="status">待考试</span>
        <span class="time">截止：{soon_dt}</span>
        <a href="/exam-ans/exam/test/startExam?examId=801&amp;courseId=10">去考试</a>
      </li>
      <li>
        <p class="mark_name">期中测试（进行中）</p>
        <span class="status">进行中</span>
        <a href="/exam-ans/exam/test/reVersionTestStartNew?examId=802&amp;courseId=10">继续考试</a>
      </li>
      <li>
        <p class="mark_name">模拟测验（已批阅）</p>
        <span class="status">已批阅</span>
        <span class="score">88分</span>
        <a href="/exam-ans/mooc2/exam/look?examId=803&amp;courseId=10">查看试卷</a>
      </li>
    </ul></div>
    """


def test_parse_deadline_iso_variants():
    now = datetime(2026, 12, 15, 10, 0, tzinfo=CHINA_TZ)
    assert parse_deadline_iso("2026-12-20 23:59", now=now) == "2026-12-20T23:59:00+08:00"
    assert parse_deadline_iso("截止：2026/12/25 18:30:15", now=now) == "2026-12-25T18:30:15+08:00"
    assert parse_deadline_iso("剩余 2天3小时15分", now=now) == "2026-12-17T13:15:00+08:00"
    assert parse_deadline_iso("无时间文本", now=now) == ""


@pytest.mark.anyio
async def test_assignments_and_detail_with_export(make_client):
    def handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return _multi_course_resp()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=_course_menu_html())
        if "/work/list" in r.url.path:
            assert r.url.params["enc"] == "wenc123"
            return httpx.Response(200, text=_work_list_html())
        if "selectWorkQuestionYiPiYue" in r.url.path:
            return httpx.Response(
                200,
                text=_graded_quiz_html() + '<a objectid="att503" filename="参考答案.pdf"></a>',
            )
        return httpx.Response(404)

    client = make_client(handler)
    all_asg = await client.list_course_assignments("10", "20")
    assert all_asg["assignment_count"] == 4
    pending = await client.list_course_assignments("10", "20", status="pending")
    assert {a["work_id"] for a in pending["assignments"]} == {"501", "502", "504"}

    detail = await client.get_assignment_detail("10", "503", "20", only_wrong=True)
    assert detail["question_count"] == 1
    assert detail["questions"][0]["question_id"] == "9002"
    assert detail["attachment_count"] == 1
    assert detail["attachments"][0]["resource_id"]

    exported = await client.get_assignment_detail(
        "10", "503", "20", export_format="markdown"
    )
    assert await AsyncPath(exported["export_path"]).is_file()
    assert "questions" not in exported


@pytest.mark.anyio
async def test_exams_hard_readonly_gate_and_safe_review(make_client):
    forbidden_hits: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        if "startExam" in r.url.path or "reVersionTestStartNew" in r.url.path:
            forbidden_hits.append(str(r.url))
            return httpx.Response(500)
        if "backclazzdata" in r.url.path:
            return _multi_course_resp()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=_course_menu_html())
        if "/exam/list" in r.url.path:
            return httpx.Response(200, text=_exam_list_html())
        if "/exam/look" in r.url.path:
            return httpx.Response(200, text=_graded_quiz_html())
        return httpx.Response(404)

    client = make_client(handler)
    exams = await client.list_course_exams("10", "20")
    by_id = {e["exam_id"]: e for e in exams["exams"]}
    assert by_id["801"]["can_view_paper"] is False
    assert by_id["802"]["can_view_paper"] is False
    assert by_id["803"]["can_view_paper"] is True

    for unsafe_id in ("801", "802"):
        with pytest.raises(ChaoxingError) as exc_info:
            await client.get_exam_detail("10", unsafe_id, "20")
        assert exc_info.value.code == UNSAFE_OPERATION
    assert forbidden_hits == []

    reviewed = await client.get_exam_detail("10", "803", "20", only_wrong=True)
    assert reviewed["question_count"] == 1
    assert reviewed["score"] == "88分"


@pytest.mark.anyio
async def test_notices_course_and_global(make_client):
    def handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return _multi_course_resp()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=_course_menu_html())
        if "/course/notice" in r.url.path:
            return httpx.Response(
                200,
                text="""<ul class="noticeList">
                <li data-id="n1"><h3 class="notice-title">调课通知</h3>
                <p class="content">本周五改期</p><span class="author">张老师</span>
                <span class="time">2026-12-14</span>
                <a objectid="noticeobj1" filename="新课表.pdf">新课表.pdf</a></li></ul>""",
            )
        if "getNoticeList" in r.url.path:
            assert r.method == "POST"
            return httpx.Response(
                200,
                json={
                    "notices": {
                        "lastGetId": "99",
                        "result": [
                            {
                                "id": 701,
                                "title": "期末考务安排",
                                "content": "<p>请携带学生证</p>",
                                "createrName": "教务处",
                                "completeTime": "2026-12-15 09:00",
                                "courseName": "操作系统",
                                "attachments": [{"objectId": "gobj1", "name": "考场表.xlsx"}],
                            }
                        ],
                    }
                },
            )
        return httpx.Response(404)

    client = make_client(handler)
    c_notices = await client.list_course_notices("10", "20")
    assert c_notices["scope"] == "course"
    assert c_notices["notice_count"] == 1
    assert c_notices["notices"][0]["attachments"][0]["resource_id"]

    g_notices = await client.list_course_notices(keyword="考务")
    assert g_notices["scope"] == "global"
    assert g_notices["notice_count"] == 1
    assert g_notices["notices"][0]["content"] == "请携带学生证"
    assert g_notices["notices"][0]["attachments"][0]["resource_id"]


@pytest.mark.anyio
async def test_upcoming_deadlines_aggregation_and_auth_fail_fast(make_client):
    def handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return _multi_course_resp()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=_course_menu_html())
        if "/work/list" in r.url.path:
            return httpx.Response(200, text=_work_list_html())
        if "/exam/list" in r.url.path:
            return httpx.Response(200, text=_exam_list_html())
        return httpx.Response(404)

    client = make_client(handler)
    progress_calls: list[tuple[int, int, str]] = []

    async def on_progress(cur: int, total: int, msg: str) -> None:
        progress_calls.append((cur, total, msg))

    res = await client.list_upcoming_deadlines(days=14, progress=on_progress)
    assert res["courses_scanned"] == 1  # Ended course (11) was excluded automatically
    assert res["complete"] is True
    assert [i["item_id"] for i in res["items"]] == ["501", "801", "502"]
    assert res["undated_count"] == 2  # work 504 + exam 802 (in_progress, no deadline)
    assert len(progress_calls) == 1

    # Auth fail-fast on 403 during deadline scan
    def auth_fail_handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return _multi_course_resp()
        if "studentcourse" in r.url.path:
            return httpx.Response(403)
        return httpx.Response(404)

    client_fail = make_client(auth_fail_handler)
    stopped = await client_fail.list_upcoming_deadlines(days=7)
    assert stopped["complete"] is False
    assert stopped["stopped_early"] is True
    assert isinstance(ChaoxingAuthError("x"), ChaoxingError)
