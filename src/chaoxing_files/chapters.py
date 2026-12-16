"""Backward-compatibility shim re-exporting chaoxing_mcp.parsers.chapters and quizzes."""

from chaoxing_mcp.parsers.chapters import (
    ANSWER_TYPE_NAMES,
    extract_marg,
    parse_card_count,
    parse_chapter_cards,
    parse_chapters,
    parse_course_menu,
    parse_quiz_page,
)

__all__ = [
    "ANSWER_TYPE_NAMES",
    "extract_marg",
    "parse_card_count",
    "parse_chapter_cards",
    "parse_chapters",
    "parse_course_menu",
    "parse_quiz_page",
]
