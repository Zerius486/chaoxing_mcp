"""Backward-compatibility shim re-exporting chaoxing_mcp.auth."""

from chaoxing_mcp.auth import (
    CHAOXING_COOKIE_DOMAINS,
    RECOMMENDED_COOKIE_NAMES,
    cleanup_expired_qr_files,
    inspect_cookie_file,
    is_chaoxing_cookie_domain,
    parse_cookie_text,
    parse_cookie_text_with_warnings,
    qr_login,
    render_png_qr_ascii,
    save_cookies,
)

__all__ = [
    "CHAOXING_COOKIE_DOMAINS",
    "RECOMMENDED_COOKIE_NAMES",
    "cleanup_expired_qr_files",
    "inspect_cookie_file",
    "is_chaoxing_cookie_domain",
    "parse_cookie_text",
    "parse_cookie_text_with_warnings",
    "qr_login",
    "render_png_qr_ascii",
    "save_cookies",
]
