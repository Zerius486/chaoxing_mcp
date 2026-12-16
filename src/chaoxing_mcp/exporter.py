"""Context-safe quiz, assignment, and exam exporter (Markdown & JSON)."""

import errno
import hashlib
import json
import os
import tempfile
from pathlib import Path

from .downloader import _resolve_conflict_path, safe_filename
from .errors import INVALID_INPUT, ChaoxingError


def filter_wrong_quizzes(quizzes: list[dict]) -> list[dict]:
    """Filter each quiz/paper down to wrong or partial questions, dropping empty entries."""
    filtered: list[dict] = []
    for qz in quizzes:
        wrong_qs = [
            q
            for q in qz.get("questions", [])
            if q.get("result") in ("wrong", "partial")
        ]
        if not wrong_qs:
            continue
        filtered.append(
            {
                **qz,
                "question_count": len(wrong_qs),
                "questions": wrong_qs,
            }
        )
    return filtered


def render_quizzes_markdown(
    title: str,
    course_name: str,
    quizzes: list[dict],
    meta: dict | None = None,
) -> str:
    """Render quizzes/papers into clean Markdown suitable for review."""
    lines: list[str] = [f"# {course_name} — {title}".strip(" —")]
    total_questions = sum(q.get("question_count", len(q.get("questions", []))) for q in quizzes)
    lines.append(f"\n> 试卷/测验数：{len(quizzes)} | 题目总数：{total_questions}")
    if meta:
        extras = []
        if meta.get("only_wrong"):
            extras.append("仅错题/半对题")
        if meta.get("status"):
            extras.append(f"状态：{meta['status']}")
        if meta.get("score"):
            extras.append(f"得分：{meta['score']}")
        if extras:
            lines.append(f"> 筛选与状态：{'；'.join(extras)}")

    for qz_idx, qz in enumerate(quizzes, 1):
        heading_parts = []
        if qz.get("chapter_number"):
            heading_parts.append(qz["chapter_number"])
        if qz.get("chapter_title"):
            heading_parts.append(qz["chapter_title"])
        qtitle = qz.get("title") or f"测验 {qz_idx}"
        if heading_parts:
            lines.append(f"\n## {qz_idx}. {' '.join(heading_parts)} — {qtitle}")
        else:
            lines.append(f"\n## {qz_idx}. {qtitle}")
        if qz.get("full_score") or qz.get("status"):
            lines.append(
                f"- 状态：`{qz.get('status', '')}` | 满分：`{qz.get('full_score', '')}` | 题量：{len(qz.get('questions', []))}"
            )
        if qz.get("font_obfuscated") and not qz.get("font_decoded"):
            lines.append("- 注意：该页面存在未完全解码的 `font-cxsecret` 字体混淆。")

        for q in qz.get("questions", []):
            qtype = f"【{q['type']}】" if q.get("type") else ""
            lines.append(f"\n### {q.get('index', '')}. {qtype}{q.get('stem', '')}")
            for opt in q.get("options", []):
                lbl = f"{opt['label']}. " if opt.get("label") else "- "
                lines.append(f"- {lbl}{opt.get('text', '')}")
            for img_i, img_url in enumerate(q.get("images", []), 1):
                lines.append(f"- [配图 {img_i}]({img_url})")
            detail_parts = []
            if q.get("my_answer"):
                detail_parts.append(f"我的答案：{q['my_answer']}")
            if q.get("correct_answer"):
                detail_parts.append(f"正确答案：{q['correct_answer']}")
            if q.get("result"):
                detail_parts.append(f"判定：{q['result']}")
            if q.get("score"):
                detail_parts.append(f"得分：{q['score']}")
            if detail_parts:
                lines.append(f"\n> {' | '.join(detail_parts)}")
            if q.get("analysis"):
                lines.append(f"\n**解析**：{q['analysis']}")

    return "\n".join(lines) + "\n"


def export_quizzes_to_file(
    download_dir: Path,
    course_name: str,
    base_name: str,
    quizzes: list[dict],
    meta: dict,
    fmt: str,
) -> dict:
    """Atomically write quizzes to Markdown or JSON under download_dir/<course>/exports/."""
    if fmt not in ("markdown", "json"):
        raise ChaoxingError("export_format 必须为 inline、markdown 或 json。", code=INVALID_INPUT)

    base_dir = download_dir.resolve()
    course_dir = safe_filename(course_name or "chaoxing")
    export_dir = (base_dir / course_dir / "exports").resolve()
    if export_dir != base_dir and not export_dir.is_relative_to(base_dir):
        raise ChaoxingError("导出目录超出允许范围。", code=INVALID_INPUT)
    export_dir.mkdir(parents=True, exist_ok=True)

    ext = ".md" if fmt == "markdown" else ".json"
    filename = safe_filename(f"{base_name}{ext}")
    if not filename.endswith(ext):
        filename = safe_filename(base_name) + ext
    target, _ = _resolve_conflict_path(export_dir / filename, "rename")

    if fmt == "markdown":
        content = render_quizzes_markdown(
            title=meta.get("title", base_name),
            course_name=course_name,
            quizzes=quizzes,
            meta=meta,
        )
    else:
        payload = {**meta, "course_name": course_name, "quizzes": quizzes}
        content = json.dumps(payload, ensure_ascii=False, indent=2)

    raw_bytes = content.encode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=export_dir, prefix=".export-", delete=False
        ) as f:
            tmp_path = Path(f.name)
            f.write(raw_bytes)
        if os.name == "nt":
            os.rename(tmp_path, target)
        else:
            try:
                os.link(tmp_path, target)
            except OSError as exc:
                if exc.errno not in (
                    errno.EPERM,
                    errno.EOPNOTSUPP,
                    errno.EXDEV,
                    errno.EINVAL,
                ):
                    raise
                if target.exists() or target.is_symlink():
                    raise FileExistsError(str(target)) from exc
                os.replace(tmp_path, target)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    return {
        "export_path": str(target),
        "export_format": fmt,
        "export_bytes": len(raw_bytes),
        "export_sha256": digest,
    }
