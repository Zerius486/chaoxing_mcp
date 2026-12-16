import json
import os
import sys

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED_TOOLS = {
    "health_check",
    "list_courses",
    "list_course_materials",
    "find_course_materials",
    "list_course_chapters",
    "get_chapter_content",
    "find_course_chapter_files",
    "get_chapter_quizzes",
    "get_course_quizzes",
    "list_course_assignments",
    "get_assignment_detail",
    "list_course_exams",
    "get_exam_detail",
    "list_course_notices",
    "list_upcoming_deadlines",
    "inspect_page",
    "resolve_object",
    "download_file",
    "download_files",
}


def test_stdio_tools_annotations_prompts_and_compat():
    async def run():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "chaoxing_mcp.server"],
            env=dict(os.environ),
        )
        with anyio.fail_after(30):
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.list_tools()
                    by_name = {t.name: t for t in result.tools}
                    assert set(by_name) == EXPECTED_TOOLS

                    # Verify ToolAnnotations & Pydantic Field descriptions/constraints
                    assert by_name["health_check"].annotations.readOnlyHint is True
                    assert by_name["list_courses"].annotations.readOnlyHint is True
                    assert by_name["download_file"].annotations.readOnlyHint is False
                    assert (
                        by_name["list_upcoming_deadlines"]
                        .inputSchema["properties"]["days"]["minimum"]
                        == 1
                    )
                    assert (
                        "description"
                        in by_name["download_file"].inputSchema["properties"]["on_conflict"]
                    )

                    # Verify health_check tool
                    health = await session.call_tool("health_check", {})
                    assert not health.isError
                    hc = json.loads(health.content[0].text)
                    assert hc["service"] == "chaoxing_mcp"
                    assert hc["version"] == "0.5.0"
                    assert "cookie_status" in hc
                    assert "font_decoder_ready" in hc

                    # Verify structured error_code on invalid batch download
                    batch = await session.call_tool(
                        "download_files", {"resource_ids": ["x"] * 51}
                    )
                    batch_json = json.loads(batch.content[0].text)
                    assert batch_json["ok"] is False
                    assert batch_json["error_code"] == "INVALID_INPUT"

                    # Verify built-in MCP Prompts
                    prompts = await session.list_prompts()
                    prompt_names = {p.name for p in prompts.prompts}
                    assert prompt_names == {
                        "review_course_quizzes",
                        "sync_course_materials",
                        "weekly_deadlines",
                    }
                    got = await session.get_prompt(
                        "weekly_deadlines", {"days": "7"}
                    )
                    assert "list_upcoming_deadlines" in got.messages[0].content.text

    anyio.run(run)


def test_stdio_backward_compat_chaoxing_files_entry():
    async def run():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "chaoxing_files.server"],
            env=dict(os.environ),
        )
        with anyio.fail_after(30):
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.list_tools()
                    assert {t.name for t in result.tools} == EXPECTED_TOOLS

    anyio.run(run)
