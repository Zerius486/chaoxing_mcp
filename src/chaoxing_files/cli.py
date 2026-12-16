"""Backward-compatibility shim re-exporting chaoxing_mcp.cli."""

from chaoxing_mcp.cli import build_parser, run_cli

__all__ = ["build_parser", "run_cli"]
