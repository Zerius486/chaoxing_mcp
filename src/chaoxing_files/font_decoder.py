"""Backward-compatibility shim re-exporting chaoxing_mcp.font_decoder."""

from chaoxing_mcp.font_decoder import (
    FontDecoder,
    build_font_table,
    extract_cxsecret_font_bytes,
)

__all__ = [
    "FontDecoder",
    "build_font_table",
    "extract_cxsecret_font_bytes",
]
