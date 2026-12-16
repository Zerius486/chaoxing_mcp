"""Backward-compatibility shim re-exporting chaoxing_mcp.client and downloader helpers."""

from chaoxing_mcp.client import ChaoxingClient
from chaoxing_mcp.downloader import safe_filename, safe_relpath
from chaoxing_mcp.errors import ChaoxingAuthError, ChaoxingError

__all__ = [
    "ChaoxingAuthError",
    "ChaoxingClient",
    "ChaoxingError",
    "safe_filename",
    "safe_relpath",
]
