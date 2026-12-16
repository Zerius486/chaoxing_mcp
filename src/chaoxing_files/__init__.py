"""Backward-compatibility shim for chaoxing_mcp."""

from chaoxing_mcp import (
    ChaoxingAuthError,
    ChaoxingClient,
    ChaoxingError,
    Settings,
    __version__,
)

__all__ = [
    "ChaoxingAuthError",
    "ChaoxingClient",
    "ChaoxingError",
    "Settings",
    "__version__",
]
