"""Backward-compatibility shim re-exporting chaoxing_mcp.parsers.parsing."""

from chaoxing_mcp.parsers.parsing import FILE_EXTENSIONS, object_url, parse_page

__all__ = ["FILE_EXTENSIONS", "object_url", "parse_page"]
