import io
import json
import os
import stat
import struct
import time
import zlib

import httpx
import pytest

from chaoxing_mcp import auth as auth_mod
from chaoxing_mcp.auth import (
    cleanup_expired_qr_files,
    inspect_cookie_file,
    parse_cookie_text_with_warnings,
    qr_login,
    render_png_qr_ascii,
)
from chaoxing_mcp.cli import build_parser, run_cli
from chaoxing_mcp.config import Settings


def _make_test_png(pixels: list[list[tuple[int, int, int]]]) -> bytes:
    height = len(pixels)
    width = len(pixels[0])
    raw = bytearray()
    for row in pixels:
        raw.append(0)
        for r, g, b in row:
            raw.extend((r, g, b))

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


def test_render_png_qr_ascii():
    # 10x10 PNG with a dark 7x7 finder-like block inside white padding
    pixels = [[(255, 255, 255) for _ in range(10)] for _ in range(10)]
    for y in range(2, 9):
        for x in range(2, 9):
            if y in (2, 8) or x in (2, 8) or (4 <= y <= 6 and 4 <= x <= 6):
                pixels[y][x] = (0, 0, 0)
    png = _make_test_png(pixels)
    ascii_qr = render_png_qr_ascii(png)
    assert ascii_qr is not None
    assert any(ch in ascii_qr for ch in ("█", "▀", "▄"))
    assert render_png_qr_ascii(b"not-a-png") is None


def test_parse_cookie_formats():
    future = int(time.time()) + 3600
    # 1. JSON array
    arr = parse_cookie_text_with_warnings(
        json.dumps(
            [
                {"name": "_uid", "value": "123", "domain": ".chaoxing.com", "expires": future},
                {"name": "other", "value": "x", "domain": ".example.com", "expires": future},
            ]
        )
    )[0]
    assert len(arr) == 1 and arr[0]["name"] == "_uid"

    # 2. Playwright storage state
    pw = parse_cookie_text_with_warnings(
        json.dumps(
            {
                "cookies": [
                    {"name": "vc3", "value": "v", "domain": ".chaoxing.com.cn"}
                ],
                "origins": [],
            }
        )
    )[0]
    assert len(pw) == 1 and pw[0]["name"] == "vc3"

    # 3. Netscape cookies.txt including #HttpOnly_
    netscape = f"""# Netscape HTTP Cookie File
#HttpOnly_.chaoxing.com\tTRUE\t/\tTRUE\t{future}\tuf\tabc
.chaoxing.com\tTRUE\t/\tFALSE\t{future}\t_d\txyz
.other.org\tTRUE\t/\tFALSE\t{future}\tskip\t1
"""
    ns_cookies = parse_cookie_text_with_warnings(netscape)[0]
    assert {c["name"] for c in ns_cookies} == {"uf", "_d"}
    assert next(c for c in ns_cookies if c["name"] == "uf")["httpOnly"] is True

    # 4. Raw Cookie header
    hdr_cookies, warnings = parse_cookie_text_with_warnings("Cookie: _uid=42; vc3=tok")
    assert {c["name"] for c in hdr_cookies} == {"_uid", "vc3"}
    assert warnings

    with pytest.raises(ValueError):
        parse_cookie_text_with_warnings("[]")


def test_inspect_cookie_file_states(tmp_path):
    p = tmp_path / "cookies.json"
    assert inspect_cookie_file(p)["status"] == "missing"

    p.write_text("{bad json", encoding="utf-8")
    assert inspect_cookie_file(p)["status"] == "invalid"

    p.write_text(
        json.dumps([{"name": "_uid", "value": "1", "domain": ".chaoxing.com", "expires": 100}]),
        encoding="utf-8",
    )
    exp = inspect_cookie_file(p)
    assert exp["status"] == "expired" and exp["expired_count"] == 1

    future = int(time.time()) + 7200
    p.write_text(
        json.dumps(
            [
                {"name": "_uid", "value": "secret-uid", "domain": ".chaoxing.com", "expires": future},
                {"name": "uf", "value": "secret-uf", "domain": ".chaoxing.com", "expires": future},
            ]
        ),
        encoding="utf-8",
    )
    ok = inspect_cookie_file(p)
    assert ok["status"] == "ok"
    assert ok["cookie_count"] == 2
    assert ok["earliest_expiry"].endswith("Z")
    assert ok["missing_recommended"] == ["_d", "vc3"]


def test_qr_login_saves_cookies_and_cleans_temp_qr(tmp_path):
    png = _make_test_png([[(0, 0, 0), (255, 255, 255)], [(255, 255, 255), (0, 0, 0)]])
    polls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login":
            return httpx.Response(
                200,
                text='<input id="uuid" value="u123"><input id="enc" value="e456">',
            )
        if request.url.path == "/createqr":
            assert request.url.params["uuid"] == "u123"
            return httpx.Response(200, content=png, headers={"content-type": "image/png"})
        if request.url.path == "/getauthstatus":
            polls["count"] += 1
            if polls["count"] == 1:
                return httpx.Response(200, json={"mes": "未登录", "type": "3", "status": False})
            if polls["count"] == 2:
                return httpx.Response(200, json={"mes": "已扫描", "type": "4", "status": False})
            return httpx.Response(
                200,
                json={"mes": "验证通过", "status": True},
                headers=[
                    ("set-cookie", "_uid=999; Domain=.chaoxing.com; Path=/"),
                    ("set-cookie", "vc3=tok999; Domain=.chaoxing.com; Path=/"),
                ],
            )
        if request.url.path == "/base":
            return httpx.Response(200, text="<html>个人中心</html>")
        return httpx.Response(404)

    cookie_file = tmp_path / ".chaoxing" / "cookies.json"
    cookie_file.parent.mkdir(parents=True, exist_ok=True)
    stale_1 = cookie_file.parent / "login_qr.png"
    stale_2 = cookie_file.parent / "login_qr_old123.png"
    unrelated = cookie_file.parent / "font_table.json"
    stale_1.write_bytes(b"old1")
    stale_2.write_bytes(b"old2")
    unrelated.write_text("{}", encoding="utf-8")

    out = io.StringIO()
    res = qr_login(
        cookie_file=cookie_file,
        transport=httpx.MockTransport(handler),
        poll_interval=0,
        out=out,
        open_window=False,
    )
    assert res["cookie_count"] == 2
    assert cookie_file.is_file()
    assert not list(cookie_file.parent.glob("login_qr*.png"))
    assert unrelated.is_file()
    saved = json.loads(cookie_file.read_text(encoding="utf-8"))
    assert {c["name"] for c in saved} == {"_uid", "vc3"}
    if os.name != "nt":
        assert stat.S_IMODE(cookie_file.stat().st_mode) == 0o600


def test_cleanup_expired_qr_files_preserves_cookies(tmp_path):
    d = tmp_path / ".chaoxing"
    d.mkdir()
    cookies = d / "cookies.json"
    cookies.write_text("[]", encoding="utf-8")
    (d / "login_qr.png").write_bytes(b"1")
    (d / "login_qr_abc.png").write_bytes(b"2")
    extra = tmp_path / "custom_qr.png"
    extra.write_bytes(b"3")

    removed = cleanup_expired_qr_files(d, extra_paths=[extra])
    assert removed == 3
    assert cookies.is_file()
    assert not (d / "login_qr.png").exists()
    assert not (d / "login_qr_abc.png").exists()
    assert not extra.exists()


def test_qr_login_window_lifecycle_expiry_and_keep_qr(tmp_path, monkeypatch):
    png = _make_test_png([[(0, 0, 0), (255, 255, 255)], [(255, 255, 255), (0, 0, 0)]])
    events = {"opened": 0, "closed": 0}

    class FakeWindow:
        def close(self) -> None:
            events["closed"] += 1

    def fake_open(qr_path, qr_bytes):
        events["opened"] += 1
        assert qr_path.is_file()
        assert qr_bytes == png
        return FakeWindow()

    monkeypatch.setattr(auth_mod, "_open_qr_window", fake_open)

    # 1. Expired QR closes window AND cleans up the expired QR file
    def expired_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login":
            return httpx.Response(200, text='<input id="uuid" value="uexp"><input id="enc" value="e1">')
        if request.url.path == "/createqr":
            return httpx.Response(200, content=png, headers={"content-type": "image/png"})
        if request.url.path == "/getauthstatus":
            return httpx.Response(200, json={"mes": "二维码已失效", "type": "2", "status": False})
        return httpx.Response(404)

    cookie_file = tmp_path / ".chaoxing" / "cookies.json"
    with pytest.raises(TimeoutError, match="失效"):
        qr_login(
            cookie_file=cookie_file,
            transport=httpx.MockTransport(expired_handler),
            poll_interval=0,
            out=io.StringIO(),
            open_window=True,
        )
    assert events == {"opened": 1, "closed": 1}
    assert not list(cookie_file.parent.glob("login_qr*.png"))

    # 2. keep_qr=True with explicit qr_output preserves explicit file while cleaning stale files
    stale = cookie_file.parent / "login_qr_stale.png"
    stale.write_bytes(b"stale")
    explicit_qr = cookie_file.parent / "login_qr_keep.png"

    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login":
            return httpx.Response(200, text='<input id="uuid" value="uok"><input id="enc" value="e2">')
        if request.url.path == "/createqr":
            return httpx.Response(200, content=png, headers={"content-type": "image/png"})
        if request.url.path == "/getauthstatus":
            return httpx.Response(
                200,
                json={"mes": "验证通过", "status": True},
                headers=[("set-cookie", "_uid=999; Domain=.chaoxing.com; Path=/")],
            )
        return httpx.Response(200, text="ok")

    qr_login(
        cookie_file=cookie_file,
        qr_output=explicit_qr,
        transport=httpx.MockTransport(ok_handler),
        poll_interval=0,
        out=io.StringIO(),
        open_window=True,
        keep_qr=True,
    )
    assert events == {"opened": 2, "closed": 2}
    assert not stale.exists()
    assert explicit_qr.is_file()


def test_open_qr_window_headless_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(auth_mod.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    qr = tmp_path / "qr.png"
    qr.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert auth_mod._open_qr_window(qr, qr.read_bytes()) is None


def test_cli_login_flags_parsed():
    args = build_parser().parse_args(["login", "--no-window", "--keep-qr", "--timeout", "60"])
    assert args.command == "login"
    assert args.no_window is True
    assert args.keep_qr is True
    assert args.timeout == 60


def test_cli_doctor_init_and_auth_import(tmp_path, capsys):
    cookie_file = tmp_path / "cookies.json"
    src = tmp_path / "raw.txt"
    src.write_text("Cookie: _uid=77; uf=abc; _d=def; vc3=ghi", encoding="utf-8")

    settings = Settings(
        cookie_file=cookie_file,
        download_dir=tmp_path / "downloads",
    )
    assert run_cli(["auth", "import", str(src), "--cookie-file", str(cookie_file)], settings) == 0
    assert cookie_file.is_file()

    assert run_cli(["doctor"], settings) == 0
    doc_out = capsys.readouterr().out
    assert "状态=ok" in doc_out
    assert "字体解码器" in doc_out

    assert run_cli(["init", "--client", "codex"], settings) == 0
    codex_out = capsys.readouterr().out
    assert "codex mcp add chaoxing_mcp" in codex_out
