"""Async streaming file downloader with directory sandboxing and conflict policies."""

import errno
import hashlib
import mimetypes
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import unquote, urljoin

import httpx
from bs4 import BeautifulSoup

from .errors import (
    FILE_EXISTS,
    INVALID_INPUT,
    PARSE_FAILED,
    RESOURCE_EXPIRED,
    ChaoxingError,
)
from .session import ChaoxingSession

_MIME_EXT_MAP = {
    "application/pdf": ".pdf",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/zip": ".zip",
    "text/plain": ".txt",
    "text/csv": ".csv",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "audio/mpeg": ".mp3",
    "video/mp4": ".mp4",
}


def safe_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:180].rstrip(" .")
    if not name or name.split(".")[0].upper() in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        name = "file_" + name
    return name


def safe_relpath(subdir: str) -> Path:
    parts = [p for p in re.split(r"[\\/]+", subdir.strip()) if p]
    if not parts:
        raise ChaoxingError("子目录路径不能为空。", code=INVALID_INPUT)
    safe_parts: list[str] = []
    for part in parts:
        if part in (".", "..") or ":" in part:
            raise ChaoxingError("子目录路径包含非法片段。", code=INVALID_INPUT)
        cleaned = safe_filename(part)
        if not cleaned or cleaned in (".", ".."):
            raise ChaoxingError("子目录路径包含非法片段。", code=INVALID_INPUT)
        safe_parts.append(cleaned)
    return Path(*safe_parts)


def _filename_from_headers(headers: httpx.Headers) -> str:
    cd = headers.get("content-disposition", "")
    if not cd:
        return ""
    m_star = re.search(r"""filename\*\s*=\s*([^;]+)""", cd, re.I)
    if m_star:
        raw = m_star.group(1).strip().strip('"').strip("'")
        if "''" in raw:
            _charset, _, encoded = raw.partition("''")
            return unquote(encoded)
        return unquote(raw)
    m_plain = re.search(r"""filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;]+)""", cd, re.I)
    if m_plain:
        raw = (m_plain.group(1) or m_plain.group(2) or "").strip().strip('"').strip("'")
        return unquote(raw)
    return ""


def _ext_from_content_type(media_type: str) -> str:
    mime = media_type.split(";", 1)[0].strip().lower()
    if not mime or mime == "application/octet-stream":
        return ""
    if mime in _MIME_EXT_MAP:
        return _MIME_EXT_MAP[mime]
    guessed = mimetypes.guess_extension(mime) or ""
    return guessed if guessed != ".bin" else ""


def _is_html_payload(prefix: bytes) -> bool:
    view = prefix.lstrip(b"\xef\xbb\xbf \t\r\n")
    while view.startswith(b"<!--"):
        end = view.find(b"-->")
        if end == -1:
            break
        view = view[end + 3 :].lstrip()
    return view.lower().startswith((b"<!doctype html", b"<html"))


def _resolve_conflict_path(target: Path, on_conflict: str) -> tuple[Path, bool]:
    if not (target.exists() or target.is_symlink()):
        return target, False
    if on_conflict == "skip":
        return target, True
    if on_conflict == "rename":
        stem = target.stem
        suffix = target.suffix
        parent = target.parent
        for idx in range(1, 10000):
            candidate = parent / f"{stem} ({idx}){suffix}"
            if not (candidate.exists() or candidate.is_symlink()):
                return candidate, False
        raise ChaoxingError("重名文件过多，无法自动生成新文件名。", code=FILE_EXISTS)
    raise ChaoxingError(
        "目标文件已存在，请指定其他 filename 或设置 on_conflict='skip'/'rename'；不会覆盖。",
        code=FILE_EXISTS,
    )


def _file_stats(path: Path, resource_id: str, skipped: bool = False) -> dict:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        while chunk := f.read(65536):
            size += len(chunk)
            digest.update(chunk)
    result: dict = {
        "path": str(path),
        "bytes": size,
        "sha256": digest.hexdigest(),
        "resource_id": resource_id,
    }
    if skipped:
        result["skipped"] = True
    return result


def _resolve_download_dir(
    session: ChaoxingSession, item: dict, subdir: str, preserve_structure: bool
) -> Path:
    base_dir = session.settings.download_dir.resolve()
    if subdir:
        dest_dir = (base_dir / safe_relpath(subdir)).resolve()
    elif preserve_structure:
        raw_parts = [item.get("course_name", ""), item.get("folder_path", "")]
        sub_segments = [
            p
            for raw in raw_parts
            if raw
            for p in re.split(r"[\\/]+", str(raw))
            if p
        ]
        if sub_segments:
            dest_dir = (base_dir / safe_relpath("/".join(sub_segments))).resolve()
        else:
            dest_dir = base_dir
    else:
        dest_dir = base_dir
    if dest_dir != base_dir and not dest_dir.is_relative_to(base_dir):
        raise ChaoxingError("目标下载目录超出允许范围。", code=INVALID_INPUT)
    return dest_dir


async def download_resource(
    session: ChaoxingSession,
    resource_id: str,
    filename: str = "",
    subdir: str = "",
    preserve_structure: bool = False,
    on_conflict: str = "error",
) -> dict:
    if on_conflict not in ("error", "skip", "rename"):
        raise ChaoxingError(
            "on_conflict 必须为 error、skip 或 rename。", code=INVALID_INPUT
        )
    await session.load_cookies()
    item = session.resources.get(resource_id)
    if not item:
        raise ChaoxingError(
            "资源 ID 已失效，请重新 list_course_materials、find_course_materials、"
            "get_chapter_content、inspect_page 或 resolve_object。",
            code=RESOURCE_EXPIRED,
            retryable=True,
            hint="重新调用对应的列表或搜索工具获取新的 resource_id 后再下载。",
        )
    dest_dir = _resolve_download_dir(session, item, subdir, preserve_structure)

    known_name = filename or str(item.get("filename") or "")
    if on_conflict == "skip" and known_name and Path(known_name).suffix:
        pre_target = dest_dir / safe_filename(known_name)
        if pre_target.is_file() and not pre_target.is_symlink():
            return _file_stats(pre_target, resource_id, skipped=True)

    url = item["url"]
    for _ in range(4):
        async with session.response(url, download=True) as r:
            media_type = r.headers.get("content-type", "").lower()
            if "text/html" in media_type:
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > 2 * 1024 * 1024:
                        raise ChaoxingError(
                            "预览页过大，未保存为文件。", code=PARSE_FAILED
                        )
                soup = BeautifulSoup(
                    buf.decode(r.encoding or "utf-8", "replace"), "html.parser"
                )
                link = soup.select_one(
                    "a.btnDown[href], a[download][href], a#download[href]"
                )
                if not link:
                    raise ChaoxingError(
                        "返回登录/预览 HTML，未找到原文件下载链接；未保存伪文件。",
                        code=PARSE_FAILED,
                    )
                url = urljoin(str(r.url), str(link["href"]))
                continue

            dest_dir.mkdir(parents=True, exist_ok=True)
            header_name = _filename_from_headers(r.headers)
            if filename:
                raw_name = filename
            else:
                item_name = str(item.get("filename") or "")
                if item_name and Path(item_name).suffix:
                    raw_name = item_name
                elif header_name:
                    raw_name = header_name
                else:
                    raw_name = item_name or resource_id
                if not Path(raw_name).suffix:
                    ext = _ext_from_content_type(media_type)
                    if ext:
                        raw_name = raw_name + ext

            name = safe_filename(raw_name)
            target, skipped = _resolve_conflict_path(dest_dir / name, on_conflict)
            if skipped:
                return _file_stats(target, resource_id, skipped=True)

            size, digest = 0, hashlib.sha256()
            head_buf = bytearray()
            head_checked = False
            temp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=dest_dir, prefix=".partial-", delete=False
                ) as f:
                    temp_path = Path(f.name)
                    async for chunk in r.aiter_bytes():
                        size += len(chunk)
                        if size > session.settings.max_bytes:
                            raise ChaoxingError(
                                "文件超过 CHAOXING_MAX_FILE_MB 限制。",
                                code=INVALID_INPUT,
                            )
                        if not head_checked:
                            head_buf.extend(chunk)
                            if len(head_buf) >= 512:
                                if _is_html_payload(bytes(head_buf)):
                                    raise ChaoxingError(
                                        "服务器返回 HTML 而非文件，下载已停止。",
                                        code=PARSE_FAILED,
                                    )
                                digest.update(head_buf)
                                f.write(head_buf)
                                head_buf.clear()
                                head_checked = True
                        else:
                            digest.update(chunk)
                            f.write(chunk)
                    if not head_checked and head_buf:
                        if _is_html_payload(bytes(head_buf)):
                            raise ChaoxingError(
                                "服务器返回 HTML 而非文件，下载已停止。",
                                code=PARSE_FAILED,
                            )
                        digest.update(head_buf)
                        f.write(head_buf)
                if size == 0:
                    raise ChaoxingError("服务器返回空文件。", code=PARSE_FAILED)
                if os.name == "nt":
                    os.rename(temp_path, target)
                else:
                    try:
                        os.link(temp_path, target)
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
                        os.replace(temp_path, target)
            finally:
                if temp_path:
                    temp_path.unlink(missing_ok=True)
            return {
                "path": str(target),
                "bytes": size,
                "sha256": digest.hexdigest(),
                "resource_id": resource_id,
            }
    raise ChaoxingError("预览下载链接循环。", code=PARSE_FAILED)
