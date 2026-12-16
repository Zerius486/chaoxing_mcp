"""Backward-compatibility shim re-exporting chaoxing_mcp.parsers.materials."""

from chaoxing_mcp.parsers.materials import (
    is_materials_url,
    parse_materials,
    to_open_args,
    update_query,
)

__all__ = [
    "is_materials_url",
    "parse_materials",
    "to_open_args",
    "update_query",
]
