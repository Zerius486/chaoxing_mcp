"""Read-only Chaoxing MCP server and client package."""

from .client import ChaoxingClient
from .config import Settings
from .errors import ChaoxingAuthError, ChaoxingError

__version__ = "0.5.0"

__all__ = [
    "ChaoxingAuthError",
    "ChaoxingClient",
    "ChaoxingError",
    "Settings",
    "__version__",
]
