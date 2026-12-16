"""Backward-compatibility shim re-exporting chaoxing_mcp.server."""

from chaoxing_mcp.server import call, client, lifespan, main, mcp

__all__ = ["call", "client", "lifespan", "main", "mcp"]

if __name__ == "__main__":
    main()
