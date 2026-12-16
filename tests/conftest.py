import json

import anyio
import httpx
import pytest

from chaoxing_mcp.client import ChaoxingClient
from chaoxing_mcp.config import Settings


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def make_client(tmp_path):
    cookie_file = tmp_path / "cookies.json"
    cookie_file.write_text(
        json.dumps(
            [
                {
                    "name": "session",
                    "value": "secret",
                    "domain": ".chaoxing.com",
                    "path": "/",
                },
            ]
        )
    )
    clients: list[ChaoxingClient] = []

    def factory(handler, limit=1024):
        client = ChaoxingClient(
            Settings(
                cookie_file=cookie_file,
                download_dir=tmp_path / "out",
                max_bytes=limit,
                request_delay_ms=0,
            ),
            httpx.MockTransport(handler),
        )
        clients.append(client)
        return client

    yield factory

    async def _close_all() -> None:
        for client in clients:
            await client.aclose()

    if clients:
        anyio.run(_close_all)
