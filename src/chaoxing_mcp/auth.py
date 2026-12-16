"""Local authentication helpers: cookie inspection, multi-format import, and QR login."""

import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

import httpx
from bs4 import BeautifulSoup

CHAOXING_COOKIE_DOMAINS = ("chaoxing.com", "chaoxing.com.cn")
RECOMMENDED_COOKIE_NAMES = ("_uid", "uf", "_d", "vc3")

_DESKTOP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def is_chaoxing_cookie_domain(domain: str) -> bool:
    bare = domain.strip().lower().lstrip(".")
    return any(
        bare == d or bare.endswith("." + d) for d in CHAOXING_COOKIE_DOMAINS
    )


def _extract_expiry(cookie: dict) -> int | None:
    raw = cookie.get("expirationDate", cookie.get("expires"))
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    return int(val)


def inspect_cookie_file(path: Path) -> dict:
    """Inspect local cookie file without network calls and without exposing secret values."""
    if not path.is_file():
        return {
            "exists": False,
            "status": "missing",
            "cookie_count": 0,
            "expired_count": 0,
            "earliest_expiry": "",
            "missing_recommended": list(RECOMMENDED_COOKIE_NAMES),
            "uid": "",
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        cookies = data.get("cookies", []) if isinstance(data, dict) else data
        if not isinstance(cookies, list) or not cookies:
            raise ValueError()
    except (OSError, ValueError, TypeError):
        return {
            "exists": True,
            "status": "invalid",
            "cookie_count": 0,
            "expired_count": 0,
            "earliest_expiry": "",
            "missing_recommended": list(RECOMMENDED_COOKIE_NAMES),
            "uid": "",
        }

    now = time.time()
    unexpired_names: set[str] = set()
    unexpired_count = 0
    expired_count = 0
    expiries: list[int] = []
    uid = ""

    for item in cookies:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain", ""))
        name = str(item.get("name", ""))
        if not domain or not name or not is_chaoxing_cookie_domain(domain):
            continue
        exp = _extract_expiry(item)
        if exp is not None and exp <= now:
            expired_count += 1
            continue
        unexpired_count += 1
        unexpired_names.add(name)
        if exp is not None:
            expiries.append(exp)
        if name in ("_uid", "UID") and not uid:
            uid = str(item.get("value", ""))

    if unexpired_count == 0:
        status = "expired" if expired_count > 0 else "invalid"
    else:
        status = "ok"

    earliest_expiry = ""
    if expiries:
        earliest_expiry = (
            datetime.fromtimestamp(min(expiries), tz=UTC)
            .isoformat()
            .replace("+00:00", "Z")
        )

    missing_rec: list[str] = []
    if "_uid" not in unexpired_names and "UID" not in unexpired_names:
        missing_rec.append("_uid")
    for req in ("uf", "_d", "vc3"):
        if req not in unexpired_names:
            missing_rec.append(req)

    return {
        "exists": True,
        "status": status,
        "cookie_count": unexpired_count,
        "expired_count": expired_count,
        "earliest_expiry": earliest_expiry,
        "missing_recommended": missing_rec,
        "uid": uid,
    }


def _filter_cookies(raw_cookies: list[dict]) -> list[dict]:
    now = time.time()
    filtered: list[dict] = []
    for c in raw_cookies:
        if not isinstance(c, dict):
            continue
        domain = str(c.get("domain", "")).strip().lower()
        name = str(c.get("name", "")).strip()
        if not domain or not name or "value" not in c:
            continue
        if not is_chaoxing_cookie_domain(domain):
            continue
        exp = _extract_expiry(c)
        if exp is not None and exp <= now:
            continue
        entry: dict = {
            "name": name,
            "value": str(c["value"]),
            "domain": domain,
            "path": str(c.get("path") or "/"),
            "secure": bool(c.get("secure", True)),
        }
        if "httpOnly" in c:
            entry["httpOnly"] = bool(c["httpOnly"])
        if exp is not None:
            entry["expirationDate"] = exp
        filtered.append(entry)
    return filtered


def parse_cookie_text_with_warnings(raw: str) -> tuple[list[dict], list[str]]:
    """Parse JSON array, Playwright storage state, Netscape cookies.txt, or Cookie header."""
    text = raw.lstrip("\ufeff").strip()
    if not text:
        raise ValueError("Cookie 内容为空。")

    warnings: list[str] = []
    parsed_list: list[dict] = []

    if text.startswith(("{", "[")):
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ValueError("Cookie JSON 解析失败。") from exc
        if isinstance(data, dict):
            cookies = data.get("cookies")
        elif isinstance(data, list):
            cookies = data
        else:
            cookies = None
        if not isinstance(cookies, list):
            raise ValueError("Cookie JSON 格式无效，需要 Cookie 数组或 Playwright storage state。")
        parsed_list = _filter_cookies(cookies)
        if not parsed_list:
            raise ValueError("未找到未过期的超星域名（chaoxing.com / chaoxing.com.cn）Cookie。")
        return parsed_list, warnings

    # Netscape cookies.txt (tab-separated, 7 columns)
    netscape_rows: list[dict] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        http_only = False
        if stripped.startswith("#HttpOnly_"):
            http_only = True
            stripped = stripped[len("#HttpOnly_") :]
        elif stripped.startswith("#"):
            continue
        parts = stripped.split("\t")
        if len(parts) == 7:
            domain, _flag, path, secure, expires, name, value = parts
            row: dict = {
                "name": name,
                "value": value,
                "domain": domain,
                "path": path or "/",
                "secure": secure.upper() == "TRUE",
                "httpOnly": http_only,
            }
            if expires.isdigit() and int(expires) > 0:
                row["expirationDate"] = int(expires)
            netscape_rows.append(row)

    if netscape_rows:
        parsed_list = _filter_cookies(netscape_rows)
        if not parsed_list:
            raise ValueError("cookies.txt 中没有未过期的超星域名 Cookie。")
        return parsed_list, warnings

    # Raw Cookie header string: "Cookie: a=1; b=2" or "a=1; b=2"
    header_val = re.sub(r"^cookie\s*:\s*", "", text, flags=re.I)
    if "=" in header_val:
        header_cookies: list[dict] = []
        for segment in header_val.split(";"):
            part = segment.strip()
            if not part or "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            if not name:
                continue
            header_cookies.append(
                {
                    "name": name,
                    "value": value.strip(),
                    "domain": ".chaoxing.com",
                    "path": "/",
                    "secure": True,
                }
            )
        parsed_list = _filter_cookies(header_cookies)
        if parsed_list:
            warnings.append(
                "从 Cookie 请求头导入可能缺少 HttpOnly 或特定子域记录，如登录失败建议使用扫码登录或完整 JSON 导出。"
            )
            return parsed_list, warnings

    raise ValueError("无法识别的 Cookie 格式；支持 JSON 数组、Playwright storage state、cookies.txt 或 Cookie 请求头。")


def parse_cookie_text(raw: str) -> list[dict]:
    cookies, _ = parse_cookie_text_with_warnings(raw)
    return cookies


def save_cookies(cookies: list[dict], path: Path) -> None:
    """Atomically write normalized Chaoxing cookies to JSON with owner-only permissions on POSIX."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".cookies-",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            json.dump(cookies, f, ensure_ascii=False, indent=2)
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _decode_png_luminance(png_bytes: bytes) -> list[list[int]] | None:
    """Decode non-interlaced 8-bit PNG bytes into an 8-bit grayscale matrix."""
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    palette: list[tuple[int, int, int]] = []
    idat = bytearray()

    while pos + 8 <= len(png_bytes):
        length, ctype = struct.unpack(">I4s", png_bytes[pos : pos + 8])
        pos += 8
        if pos + length + 4 > len(png_bytes):
            return None
        chunk = png_bytes[pos : pos + length]
        pos += length + 4  # skip CRC
        if ctype == b"IHDR":
            if length != 13:
                return None
            width, height, bit_depth, color_type, _comp, _filt, interlace = (
                struct.unpack(">IIBBBBB", chunk)
            )
            if bit_depth != 8 or interlace != 0 or color_type not in (0, 2, 3, 4, 6):
                return None
            if width <= 0 or height <= 0 or width > 2048 or height > 2048:
                return None
        elif ctype == b"PLTE":
            palette = [
                (chunk[i], chunk[i + 1], chunk[i + 2])
                for i in range(0, len(chunk) - (len(chunk) % 3), 3)
            ]
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break

    if width == 0 or height == 0 or not idat:
        return None
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    stride = width * bpp
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    if len(raw) < height * (1 + stride):
        return None

    prev_row = bytearray(stride)
    matrix: list[list[int]] = []
    idx = 0
    for _y in range(height):
        filt = raw[idx]
        idx += 1
        row = bytearray(raw[idx : idx + stride])
        idx += stride
        if filt == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif filt == 2:
            for i in range(stride):
                row[i] = (row[i] + prev_row[i]) & 0xFF
        elif filt == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev_row[i]) >> 1)) & 0xFF
        elif filt == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev_row[i]
                c = prev_row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(a, b, c)) & 0xFF
        elif filt != 0:
            return None
        prev_row = row

        lum_row: list[int] = []
        if color_type == 0:
            lum_row = list(row)
        elif color_type == 4:
            lum_row = [row[i] for i in range(0, stride, 2)]
        elif color_type == 3:
            for p_idx in row:
                if p_idx < len(palette):
                    r, g, b = palette[p_idx]
                    lum_row.append((77 * r + 150 * g + 29 * b) >> 8)
                else:
                    lum_row.append(255)
        else:
            step = bpp
            for i in range(0, stride, step):
                r, g, b = row[i], row[i + 1], row[i + 2]
                lum_row.append((77 * r + 150 * g + 29 * b) >> 8)
        matrix.append(lum_row)
    return matrix


def render_png_qr_ascii(png_bytes: bytes) -> str | None:
    """Render a PNG QR image as compact terminal Unicode half-blocks."""
    lum = _decode_png_luminance(png_bytes)
    if lum is None:
        return None
    h = len(lum)
    w = len(lum[0])
    dark = [[cell < 128 for cell in row] for row in lum]

    ys = [y for y in range(h) if any(dark[y])]
    xs = [x for x in range(w) if any(dark[y][x] for y in range(h))]
    if not ys or not xs:
        return None
    y0, y1 = ys[0], ys[-1]
    x0, x1 = xs[0], xs[-1]
    crop_w = x1 - x0 + 1
    crop_h = y1 - y0 + 1

    # Estimate QR module size from run lengths along the top finder-pattern row.
    runs: list[int] = []
    cur = dark[y0][x0]
    run_len = 0
    for x in range(x0, x1 + 1):
        if dark[y0][x] == cur:
            run_len += 1
        else:
            runs.append(run_len)
            cur = dark[y0][x]
            run_len = 1
    runs.append(run_len)
    mod = max(1, min(runs))
    if runs[0] >= 7 and len(runs) >= 3:
        candidate = max(1, round(runs[0] / 7))
        if candidate > 1:
            mod = candidate
    else:
        g = 0
        for r in runs:
            g = math.gcd(g, r)
        if g > 1:
            mod = g

    cols = max(1, round(crop_w / mod))
    rows = max(1, round(crop_h / mod))
    if cols > 64 or rows > 64:
        scale = max(cols / 45, rows / 45)
        cols = max(1, int(cols / scale))
        rows = max(1, int(rows / scale))

    grid: list[list[bool]] = [[False] * (cols + 2)]
    for ry in range(rows):
        sy = min(y1, y0 + int((ry + 0.5) * crop_h / rows))
        row_bits = [False]
        for rx in range(cols):
            sx = min(x1, x0 + int((rx + 0.5) * crop_w / cols))
            row_bits.append(dark[sy][sx])
        row_bits.append(False)
        grid.append(row_bits)
    grid.append([False] * (cols + 2))

    # Light module -> '█' (white paper), dark module -> ' ' (black ink on dark terminals).
    lines: list[str] = []
    for y in range(0, len(grid), 2):
        top = grid[y]
        bot = grid[y + 1] if y + 1 < len(grid) else [False] * len(top)
        chars = []
        for t, b in zip(top, bot, strict=False):
            if not t and not b:
                chars.append("█")
            elif not t and b:
                chars.append("▀")
            elif t and not b:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines)


_TK_QR_SCRIPT = """
import sys, tkinter as tk
path, title = sys.argv[1], sys.argv[2]
root = tk.Tk()
root.title(title)
root.configure(bg="white")
root.resizable(False, False)
img = tk.PhotoImage(file=path)
w = img.width()
if 0 < w < 260:
    img = img.zoom(max(2, (260 + w - 1) // w))
lbl = tk.Label(root, image=img, bg="white", padx=16, pady=12)
lbl.pack()
msg = tk.Label(
    root,
    text="请使用手机学习通 App 扫码并确认登录\\n登录成功后此窗口将自动关闭",
    bg="white",
    fg="#222222",
    font=("Sans", 10),
    pady=8,
)
msg.pack()
root.update_idletasks()
sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
ww, wh = root.winfo_width(), root.winfo_height()
root.geometry(f"+{max(0, (sw - ww) // 2)}+{max(0, (sh - wh) // 2)}")
root.lift()
root.mainloop()
""".strip()


def cleanup_expired_qr_files(
    directory: Path,
    extra_paths: Iterable[Path] = (),
    exclude: Iterable[Path] = (),
) -> int:
    """Remove stale/expired QR images in directory and extra_paths; never touch cookies."""
    excluded = {p.resolve() for p in exclude}
    candidates: list[Path] = []
    if directory.is_dir():
        for pattern in ("login_qr.png", "login_qr_*.png"):
            candidates.extend(directory.glob(pattern))
    candidates.extend(extra_paths)

    seen: set[Path] = set()
    removed = 0
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in excluded or resolved in seen:
            continue
        seen.add(resolved)
        if path.is_file() or path.is_symlink():
            try:
                path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


def _has_gui_display() -> bool:
    if sys.platform.startswith("win") or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


@dataclass
class _QRWindowHandle:
    method: str
    process: subprocess.Popen | None = None

    def close(self) -> None:
        if self.method == "tk" and self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self.process.kill()


def _open_qr_window(qr_path: Path, qr_bytes: bytes) -> _QRWindowHandle | None:
    """Open a lightweight GUI window displaying the QR image; return handle or None."""
    if not _has_gui_display():
        return None

    if qr_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        try:
            proc = subprocess.Popen(
                [sys.executable, "-c", _TK_QR_SCRIPT, str(qr_path), "超星学习通扫码登录"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(0.15)
            if proc.poll() is None:
                return _QRWindowHandle(method="tk", process=proc)
        except OSError:
            pass

    try:
        if sys.platform.startswith("win"):
            os.startfile(str(qr_path))  # type: ignore[attr-defined]
            return _QRWindowHandle(method="system")
        if sys.platform == "darwin":
            subprocess.Popen(
                ["open", str(qr_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return _QRWindowHandle(method="system")
        opener = shutil.which("xdg-open")
        if opener:
            subprocess.Popen(
                [opener, str(qr_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return _QRWindowHandle(method="system")
    except OSError:
        pass
    return None


def qr_login(
    cookie_file: Path,
    timeout_sec: int = 180,
    qr_output: Path | None = None,
    transport=None,
    poll_interval: float = 2.5,
    out: TextIO = sys.stderr,
    open_window: bool = True,
    keep_qr: bool = False,
) -> dict:
    """Perform Chaoxing QR code login and save resulting cookies locally."""
    cleanup_expired_qr_files(cookie_file.parent)

    with httpx.Client(
        transport=transport,
        timeout=httpx.Timeout(connect=15.0, read=30.0, write=30.0, pool=30.0),
        follow_redirects=True,
        headers=_DESKTOP_HEADERS,
    ) as client:
        login_resp = client.get(
            "https://passport2.chaoxing.com/login",
            params={
                "fid": "",
                "newversion": "true",
                "refer": "https://i.chaoxing.com",
            },
        )
        login_resp.raise_for_status()
        soup = BeautifulSoup(login_resp.text, "html.parser")
        uuid_el = soup.select_one("input#uuid")
        enc_el = soup.select_one("input#enc")
        uuid = str(uuid_el.get("value", "")).strip() if uuid_el else ""
        enc = str(enc_el.get("value", "")).strip() if enc_el else ""
        if not uuid or not enc:
            raise ValueError("未能从登录页提取 uuid/enc，超星登录页结构可能已变化。")

        qr_resp = client.get(
            "https://passport2.chaoxing.com/createqr",
            params={"uuid": uuid, "fid": "-1"},
        )
        qr_resp.raise_for_status()

        qr_path = qr_output or (cookie_file.parent / f"login_qr_{uuid[:8]}.png")
        qr_path.parent.mkdir(parents=True, exist_ok=True)
        qr_path.write_bytes(qr_resp.content)

        window: _QRWindowHandle | None = None
        try:
            if open_window:
                window = _open_qr_window(qr_path, qr_resp.content)
            ascii_qr = render_png_qr_ascii(qr_resp.content)
            if ascii_qr:
                print(ascii_qr, file=out)
            if window is not None:
                print("已自动弹出二维码窗口，请使用手机学习通 App 扫码并确认登录...", file=out)
            else:
                print("请使用手机学习通 App 扫码并确认登录...", file=out)
            print(f"二维码图片位置: {qr_path}", file=out)

            deadline = time.monotonic() + timeout_sec
            scanned_notified = False
            while time.monotonic() < deadline:
                status_resp = client.post(
                    "https://passport2.chaoxing.com/getauthstatus",
                    data={"enc": enc, "uuid": uuid},
                )
                status_resp.raise_for_status()
                payload = status_resp.json()
                if payload.get("status") is True:
                    break
                stype = str(payload.get("type", ""))
                if stype == "4" and not scanned_notified:
                    print("已扫码，请在手机学习通 App 上点击确认登录...", file=out)
                    scanned_notified = True
                elif stype == "2":
                    raise TimeoutError("二维码已失效，请重新运行登录命令。")
                elif stype == "6":
                    raise ValueError("用户已在手机端取消登录。")
                if poll_interval > 0:
                    time.sleep(poll_interval)
            else:
                raise TimeoutError(f"等待扫码超时（{timeout_sec} 秒），请重试。")

            # Touch personal center read-only to populate all session cookies.
            try:
                client.get("https://i.chaoxing.com/base")
            except httpx.HTTPError:
                pass

            cookies: list[dict] = []
            for c in client.cookies.jar:
                if not is_chaoxing_cookie_domain(c.domain):
                    continue
                item: dict = {
                    "name": c.name,
                    "value": c.value or "",
                    "domain": c.domain,
                    "path": c.path or "/",
                    "secure": bool(c.secure),
                }
                if c.expires:
                    item["expirationDate"] = int(c.expires)
                cookies.append(item)

            if not cookies:
                raise ValueError("扫码验证通过，但未获取到有效的超星 Cookie。")

            save_cookies(cookies, cookie_file)
            return {
                "cookie_file": str(cookie_file),
                "cookie_count": len(cookies),
            }
        finally:
            if window is not None:
                window.close()
            if keep_qr:
                removed = cleanup_expired_qr_files(
                    cookie_file.parent, exclude=[qr_path]
                )
            else:
                removed = cleanup_expired_qr_files(
                    cookie_file.parent, extra_paths=[qr_path]
                )
            if removed > 0:
                print("已自动清理过期二维码图片。", file=out)
