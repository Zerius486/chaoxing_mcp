"""Async HTTP session, cookie lifecycle, URL safety validation, and caches."""

import asyncio
import hashlib
import http.cookiejar
import json
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import PurePosixPath
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from .config import Settings
from .errors import (
    AUTH_EXPIRED,
    COOKIE_INVALID,
    COOKIE_MISSING,
    DOMAIN_NOT_ALLOWED,
    INVALID_INPUT,
    PARSE_FAILED,
    RATE_LIMITED,
    UNSAFE_OPERATION,
    ChaoxingAuthError,
    ChaoxingError,
)
from .parsers.parsing import FILE_EXTENSIONS

STORAGE_HOSTS = (
    "d0.cldisk.com",
    "s3.ananas.chaoxing.com",
    "d0.ananas.chaoxing.com",
    "cs-ans.chaoxing.com",
    "p.ananas.chaoxing.com",
)

READONLY_POST_WHITELIST = frozenset(
    {
        "https://notice.chaoxing.com/pc/notice/getNoticeList",
    }
)

_UNSAFE_EXAM_PATH_RE = re.compile(
    r"(?:startExam|enterExam|reVersionTestStartNew|testPaperNew|doExam|takeExam|gotoExam)",
    re.I,
)


class ChaoxingSession:
    """Async session managing Chaoxing cookies, security boundaries, and caches."""

    def __init__(self, settings: Settings, transport=None):
        self.settings = settings
        self.http = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=30.0),
            follow_redirects=False,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
        )
        self._cookie_lock = asyncio.Lock()
        self.resources: dict[str, dict] = {}
        self._cookie_stamp: tuple[int, int] | None = None
        self._cookie_uid: str | None = None
        self.courses_cache: tuple[float, list[dict]] | None = None
        self.material_base_cache: dict[tuple[str, str], dict] = {}
        self.course_menu_cache: dict[tuple[str, str], dict] = {}
        self.assignment_urls: dict[tuple[str, str, str], str] = {}
        self.exam_records: dict[tuple[str, str, str], dict] = {}

    async def aclose(self) -> None:
        await self.http.aclose()

    def _is_storage_host(self, host: str) -> bool:
        if any(host == d or host.endswith("." + d) for d in STORAGE_HOSTS):
            return True
        return not any(
            host == d or host.endswith("." + d)
            for d in ("chaoxing.com", "chaoxing.com.cn")
        )

    def validate_url(self, url: str, download: bool = False) -> None:
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        if p.scheme != "https" or p.username or p.password or p.port not in (None, 443):
            raise ChaoxingError(
                "只允许 HTTPS 超星资源地址（默认 443 端口）。",
                code=INVALID_INPUT,
            )
        if not any(
            host == d or host.endswith("." + d) for d in self.settings.allowed_domains
        ):
            raise ChaoxingError(
                f"资源域名 {host!r} 不在允许列表中；可在本地配置 CHAOXING_EXTRA_DOMAINS。",
                code=DOMAIN_NOT_ALLOWED,
                hint="确认该域名为可信文件域名后，将其加入环境变量 CHAOXING_EXTRA_DOMAINS 并重启服务。",
                details={"host": host},
            )
        if _UNSAFE_EXAM_PATH_RE.search(p.path):
            raise ChaoxingError(
                "只读服务严禁访问开考或作答入口。",
                code=UNSAFE_OPERATION,
            )
        if not self._is_storage_host(host):
            ext = PurePosixPath(p.path).suffix.lower().lstrip(".")
            if not (download and ext in FILE_EXTENSIONS):
                if re.search(
                    r"(?:submit|delete|remove|signIn|signOut|logout)", p.path, re.I
                ):
                    raise ChaoxingError(
                        "只读服务不访问提交、删除、签到或退出接口。",
                        code=UNSAFE_OPERATION,
                    )

    async def load_cookies(self) -> None:
        async with self._cookie_lock:
            path = self.settings.cookie_file
            if not path.is_file():
                raise ChaoxingError(
                    "缺少本地 Cookie 文件，请运行 chaoxing_mcp login 或按 README 导出已登录的超星 Cookie。",
                    code=COOKIE_MISSING,
                    hint="在终端执行 chaoxing_mcp login 扫码登录。",
                )
            stamp = (path.stat().st_mtime_ns, path.stat().st_size)
            if stamp == self._cookie_stamp:
                return
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                cookies = data.get("cookies", []) if isinstance(data, dict) else data
                if not isinstance(cookies, list) or not cookies:
                    raise ValueError()
                jar = http.cookiejar.CookieJar()
                new_uid = ""
                for c in cookies:
                    domain = str(c["domain"]).lower()
                    bare = domain.lstrip(".")
                    if not any(
                        bare == d or bare.endswith("." + d)
                        for d in ("chaoxing.com", "chaoxing.com.cn")
                    ):
                        continue
                    expires = c.get("expirationDate", c.get("expires"))
                    expires = int(expires) if expires and float(expires) > 0 else None
                    if expires and expires <= time.time():
                        continue
                    cname = str(c["name"])
                    cval = str(c["value"])
                    if cname in ("_uid", "UID") and cval and not new_uid:
                        new_uid = cval
                    jar.set_cookie(
                        http.cookiejar.Cookie(
                            0,
                            cname,
                            cval,
                            None,
                            False,
                            domain,
                            domain.startswith("."),
                            domain.startswith("."),
                            str(c.get("path", "/")),
                            True,
                            True,
                            expires,
                            expires is None,
                            None,
                            None,
                            {},
                            False,
                        )
                    )
                if not list(jar):
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                raise ChaoxingError(
                    "Cookie JSON 格式错误、已过期或不包含超星域名。",
                    code=COOKIE_INVALID,
                    hint="请重新运行 chaoxing_mcp login 或通过 chaoxing_mcp auth import 重新导入。",
                ) from None
            self.http.cookies = httpx.Cookies(jar)
            self.courses_cache = None
            self.material_base_cache.clear()
            self.course_menu_cache.clear()
            self.assignment_urls.clear()
            self.exam_records.clear()
            if not new_uid or new_uid != self._cookie_uid:
                self.resources.clear()
            self._cookie_uid = new_uid
            self._cookie_stamp = stamp

    def _check_auth_url(self, url_str: str, status_code: int = 200) -> None:
        lower = url_str.lower()
        if any(s in lower for s in ("antispider", "verifycode/studychapter")):
            raise ChaoxingAuthError(
                "登录已失效、无访问权限或触发频控/人工验证码，请稍后重试或在浏览器完成后更新 Cookie。",
                code=RATE_LIMITED,
                retryable=True,
            )
        if status_code == 202:
            raise ChaoxingAuthError(
                "登录已失效、无访问权限或触发频控/人工验证码，请稍后重试或在浏览器完成后更新 Cookie。",
                code=RATE_LIMITED,
                retryable=True,
            )
        if status_code in (401, 403) or "passport2.chaoxing.com/login" in lower:
            raise ChaoxingAuthError(
                "登录已失效、无访问权限或触发频控/人工验证码，请稍后重试或在浏览器完成后更新 Cookie。",
                code=AUTH_EXPIRED,
                retryable=True,
            )

    @asynccontextmanager
    async def response(
        self, url: str, download: bool = False
    ) -> AsyncIterator[httpx.Response]:
        await self.load_cookies()
        retry_delays = (0.5, 1.5) if self.settings.request_delay_ms > 0 else (0.0, 0.0)
        for _ in range(8):
            self.validate_url(url, download=download)
            self._check_auth_url(url)
            host = (urlsplit(url).hostname or "").lower()
            headers = (
                {"Referer": "https://mooc1.chaoxing.com/"}
                if download
                or any(
                    host == d or host.endswith("." + d)
                    for d in ("chaoxing.com", "chaoxing.com.cn")
                )
                else {}
            )
            redirect_target = None
            for attempt in range(3):
                try:
                    async with self.http.stream("GET", url, headers=headers) as resp:
                        if resp.is_redirect:
                            location = resp.headers.get("location")
                            if not location:
                                raise ChaoxingError(
                                    "重定向缺少目标地址。", code=PARSE_FAILED
                                )
                            redirect_target = urljoin(url, location)
                            break
                        self._check_auth_url(str(resp.url), resp.status_code)
                        if resp.status_code in (502, 503, 504) and attempt < 2:
                            delay = retry_delays[attempt]
                            if delay > 0:
                                await asyncio.sleep(delay)
                            continue
                        resp.raise_for_status()
                        yield resp
                        return
                except httpx.TransportError:
                    if attempt < 2:
                        delay = retry_delays[attempt]
                        if delay > 0:
                            await asyncio.sleep(delay)
                        continue
                    raise
            if redirect_target is not None:
                url = redirect_target
                continue
        raise ChaoxingError("重定向次数过多。", code=PARSE_FAILED)

    async def post_readonly_json(
        self, url: str, data: dict, referer: str
    ) -> dict:
        if url not in READONLY_POST_WHITELIST:
            raise ChaoxingError(
                "只读服务拒绝向非白名单接口发起 POST 请求。",
                code=UNSAFE_OPERATION,
            )
        await self.load_cookies()
        self.validate_url(url)
        retry_delays = (0.5, 1.5) if self.settings.request_delay_ms > 0 else (0.0, 0.0)
        headers = {"Referer": referer}
        for attempt in range(3):
            try:
                resp = await self.http.post(url, data=data, headers=headers)
                if resp.is_redirect:
                    self._check_auth_url(resp.headers.get("location", ""), 302)
                    raise ChaoxingAuthError("需要重新登录或人工验证，请更新 Cookie。")
                self._check_auth_url(str(resp.url), resp.status_code)
                if resp.status_code in (502, 503, 504) and attempt < 2:
                    delay = retry_delays[attempt]
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                resp.raise_for_status()
                try:
                    parsed = resp.json()
                except ValueError as exc:
                    raise ChaoxingError(
                        "通知接口未返回 JSON，请检查登录状态。", code=PARSE_FAILED
                    ) from exc
                if not isinstance(parsed, dict):
                    raise ChaoxingError(
                        "通知接口返回格式异常。", code=PARSE_FAILED
                    )
                return parsed
            except httpx.TransportError:
                if attempt < 2:
                    delay = retry_delays[attempt]
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                raise
        raise ChaoxingError("请求失败。", code=PARSE_FAILED)

    async def throttle(self) -> None:
        if self.settings.request_delay_ms > 0:
            await asyncio.sleep(self.settings.request_delay_ms / 1000.0)

    async def get_page(self, url: str) -> tuple[str, str]:
        async with self.response(url) as r:
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > 8 * 1024 * 1024:
                    raise ChaoxingError(
                        "页面超过 8 MiB；请使用下载工具获取文件。",
                        code=INVALID_INPUT,
                    )
            text = buf.decode(r.encoding or "utf-8", errors="replace")
            soup = BeautifulSoup(text, "html.parser")
            if (
                soup.select_one('input[type="password"]')
                or "antispiderShowVerify" in text
                or "verifycode/studychapter" in text.lower()
            ):
                code = (
                    RATE_LIMITED
                    if (
                        "antispiderShowVerify" in text
                        or "verifycode/studychapter" in text.lower()
                    )
                    else AUTH_EXPIRED
                )
                raise ChaoxingAuthError(
                    "需要重新登录或人工验证，请更新 Cookie。",
                    code=code,
                )
            return text, str(r.url)

    def register(self, item: dict, download: bool = True) -> dict:
        self.validate_url(item["url"], download=download)
        resource_id = hashlib.sha256(item["url"].encode()).hexdigest()[:24]
        self.resources[resource_id] = dict(item)
        return {"resource_id": resource_id, **item}
