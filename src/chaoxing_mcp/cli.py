"""Local CLI subcommands for chaoxing_mcp."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from .auth import (
    inspect_cookie_file,
    parse_cookie_text_with_warnings,
    qr_login,
    save_cookies,
)
from .client import ChaoxingClient
from .config import ROOT, Settings
from .errors import ChaoxingError
from .font_decoder import FontDecoder, build_font_table


def _render_client_config(client_name: str, settings: Settings) -> str:
    py_path = Path(os.path.abspath(sys.executable)).as_posix()
    cookie_path = settings.cookie_file.resolve().as_posix()
    download_path = settings.download_dir.resolve().as_posix()

    if client_name == "codex":
        return (
            f'codex mcp add chaoxing_mcp \\\n'
            f'  --env "CHAOXING_COOKIE_FILE={cookie_path}" \\\n'
            f'  --env "CHAOXING_DOWNLOAD_DIR={download_path}" \\\n'
            f'  -- "{py_path}" -m chaoxing_mcp.server\n\n'
            f"# 或写入 ~/.codex/config.toml:\n"
            f"[mcp_servers.chaoxing_mcp]\n"
            f'command = "{py_path}"\n'
            f'args = ["-m", "chaoxing_mcp.server"]\n'
            f"tool_timeout_sec = 600\n\n"
            f"[mcp_servers.chaoxing_mcp.env]\n"
            f'CHAOXING_COOKIE_FILE = "{cookie_path}"\n'
            f'CHAOXING_DOWNLOAD_DIR = "{download_path}"'
        )
    if client_name == "dsh":
        return (
            "- insert:\n"
            "    - id: mcp-chaoxing-mcp\n"
            '      name: "@deepseek-ai/dsh-mcp-client"\n'
            "      config:\n"
            "        serverName: chaoxing_mcp\n"
            "        transport: stdio\n"
            f"        command: {py_path}\n"
            '        args: ["-m", "chaoxing_mcp.server"]\n'
            "        env:\n"
            f"          CHAOXING_COOKIE_FILE: {cookie_path}\n"
            f"          CHAOXING_DOWNLOAD_DIR: {download_path}\n"
            "        toolCallTimeoutMs: 600000"
        )

    server_entry = {
        "command": py_path,
        "args": ["-m", "chaoxing_mcp.server"],
        "env": {
            "CHAOXING_COOKIE_FILE": cookie_path,
            "CHAOXING_DOWNLOAD_DIR": download_path,
        },
    }
    if client_name == "antigravity":
        server_entry["timeoutSeconds"] = 600
    return json.dumps(
        {"mcpServers": {"chaoxing_mcp": server_entry}}, ensure_ascii=False, indent=2
    )


async def _verify_online_courses(settings: Settings) -> list[dict]:
    client = ChaoxingClient(settings)
    try:
        return await client.list_courses()
    finally:
        await client.aclose()


def _cmd_login(args: argparse.Namespace, settings: Settings) -> int:
    cookie_file = Path(args.cookie_file) if args.cookie_file else settings.cookie_file
    qr_file = Path(args.qr_file) if args.qr_file else None
    try:
        res = qr_login(
            cookie_file=cookie_file,
            timeout_sec=args.timeout,
            qr_output=qr_file,
            out=sys.stdout,
            open_window=not args.no_window,
            keep_qr=args.keep_qr,
        )
    except Exception as exc:
        print(f"登录失败: {exc}", file=sys.stderr)
        return 1

    print(f"已保存 {res['cookie_count']} 条超星 Cookie 至 {res['cookie_file']}")
    if not args.no_verify:
        try:
            courses = asyncio.run(
                _verify_online_courses(Settings(cookie_file=cookie_file))
            )
            print(f"在线校验成功：当前账号可访问 {len(courses)} 门课程。")
        except ChaoxingError as exc:
            print(f"警告：Cookie 已保存，但在线校验课程失败：{exc}", file=sys.stderr)
    return 0


def _cmd_auth_import(args: argparse.Namespace, settings: Settings) -> int:
    cookie_file = Path(args.cookie_file) if args.cookie_file else settings.cookie_file
    if args.source == "-":
        raw = sys.stdin.read()
    else:
        src = Path(args.source)
        if not src.is_file():
            print(f"找不到源文件: {src}", file=sys.stderr)
            return 1
        raw = src.read_text(encoding="utf-8-sig")

    try:
        cookies, warnings = parse_cookie_text_with_warnings(raw)
        save_cookies(cookies, cookie_file)
    except (ValueError, OSError) as exc:
        print(f"导入失败: {exc}", file=sys.stderr)
        return 1

    info = inspect_cookie_file(cookie_file)
    print(f"成功导入 {info['cookie_count']} 条超星 Cookie 至 {cookie_file}")
    if info["earliest_expiry"]:
        print(f"最早过期时间 (UTC): {info['earliest_expiry']}")
    if info["missing_recommended"]:
        print(f"提示：缺少推荐字段 {', '.join(info['missing_recommended'])}")
    for w in warnings:
        print(f"警告：{w}", file=sys.stderr)
    return 0


def _cmd_doctor(args: argparse.Namespace, settings: Settings) -> int:
    cookie_info = inspect_cookie_file(settings.cookie_file)
    decoder = FontDecoder(settings.font_table_file, settings.font_ref_file)
    font_ready = decoder.is_ready()

    dl_dir = settings.download_dir
    dl_writable = False
    try:
        if dl_dir.exists():
            dl_writable = dl_dir.is_dir()
        else:
            dl_writable = dl_dir.parent.exists()
    except OSError:
        dl_writable = False

    print("服务版本: chaoxing_mcp 0.5.0")
    print(f"项目目录: {ROOT}")
    print(
        f"Cookie 文件: {settings.cookie_file} "
        f"(存在={cookie_info['exists']}, 状态={cookie_info['status']})"
    )
    if cookie_info["exists"]:
        print(
            f"  有效条数: {cookie_info['cookie_count']}, 已过期: {cookie_info['expired_count']}, "
            f"最早过期: {cookie_info['earliest_expiry'] or '会话级/未知'}"
        )
        if cookie_info["missing_recommended"]:
            print(f"  缺少推荐字段: {', '.join(cookie_info['missing_recommended'])}")
    print(f"下载目录: {dl_dir} (可写/可创建={dl_writable})")
    print(
        f"字体解码器: {'就绪' if font_ready else '未配置'} "
        f"(table={settings.font_table_file or '无'}, ref_font={settings.font_ref_file or '无'})"
    )
    print(f"允许域名: {', '.join(settings.allowed_domains)}")

    if args.online:
        try:
            courses = asyncio.run(_verify_online_courses(settings))
            print(f"在线课程检查: 成功，可访问 {len(courses)} 门课程。")
        except Exception as exc:
            print(f"在线课程检查: 失败 ({exc})", file=sys.stderr)
            return 1
    return 0


def _cmd_init(args: argparse.Namespace, settings: Settings) -> int:
    print(_render_client_config(args.client, settings))
    return 0


def _cmd_font_build(args: argparse.Namespace, settings: Settings) -> int:
    font_path = Path(args.font_path)
    if not font_path.is_file():
        print(f"找不到字体文件: {font_path}", file=sys.stderr)
        return 1
    output = (
        Path(args.output)
        if args.output
        else (settings.cookie_file.parent / "font_table.json")
    )
    try:
        summary = build_font_table(font_path, output)
    except Exception as exc:
        print(f"生成字体映射表失败: {exc}", file=sys.stderr)
        return 1
    print(
        f"已生成字体解码表: {summary['output_path']} "
        f"(raw_md5={summary['raw_md5_entries']}, contour={summary['contour_entries']})"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chaoxing_mcp",
        description="学习通只读 MCP 服务与本地管理工具（无子命令时默认启动 stdio MCP 服务）",
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("serve", help="启动 stdio MCP 服务")

    p_login = sub.add_parser("login", help="使用学习通 App 扫码登录并保存本地 Cookie")
    p_login.add_argument(
        "--cookie-file", help="Cookie 保存路径（默认读取 CHAOXING_COOKIE_FILE）"
    )
    p_login.add_argument(
        "--timeout", type=int, default=180, help="扫码等待超时秒数（默认 180）"
    )
    p_login.add_argument(
        "--qr-file", help="指定二维码图片写入路径（默认临时路径，结束后自动清理）"
    )
    p_login.add_argument(
        "--no-window",
        action="store_true",
        help="禁用自动弹窗展示二维码（适用于无图形界面的 SSH 终端）",
    )
    p_login.add_argument(
        "--keep-qr",
        action="store_true",
        help="登录后保留当前二维码图片（默认自动删除所有过期二维码）",
    )
    p_login.add_argument(
        "--no-verify", action="store_true", help="保存后跳过在线课程验证"
    )

    p_auth = sub.add_parser("auth", help="Cookie 管理工具")
    auth_sub = p_auth.add_subparsers(dest="auth_command", required=True)
    p_import = auth_sub.add_parser(
        "import", help="导入 JSON / cookies.txt / Cookie 请求头"
    )
    p_import.add_argument("source", help="Cookie 文件路径，或 '-' 从标准输入读取")
    p_import.add_argument("--cookie-file", help="目标保存路径")

    p_doc = sub.add_parser(
        "doctor", help="检查本地配置、Cookie 状态与字体解码就绪情况"
    )
    p_doc.add_argument(
        "--online", action="store_true", help="联网调用 list_courses 验证登录"
    )

    p_init = sub.add_parser("init", help="生成各 MCP 客户端的配置片段")
    p_init.add_argument(
        "--client",
        choices=("antigravity", "codex", "dsh", "claude", "generic"),
        default="generic",
        help="目标客户端类型",
    )

    p_font = sub.add_parser("font", help="字体反混淆解码表工具")
    font_sub = p_font.add_subparsers(dest="font_command", required=True)
    p_build = font_sub.add_parser(
        "build-table", help="从本地 TTF/TTC 参考字体生成离线解码表"
    )
    p_build.add_argument(
        "font_path", help="本地参考字体路径（如 思源黑体/NotoSansCJK/宋体 .ttf/.ttc）"
    )
    p_build.add_argument(
        "-o", "--output", help="输出 JSON 路径（默认 .chaoxing/font_table.json）"
    )

    return parser


def run_cli(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = settings or Settings()

    if args.command in (None, "serve"):
        return 0
    if args.command == "login":
        return _cmd_login(args, cfg)
    if args.command == "auth" and args.auth_command == "import":
        return _cmd_auth_import(args, cfg)
    if args.command == "doctor":
        return _cmd_doctor(args, cfg)
    if args.command == "init":
        return _cmd_init(args, cfg)
    if args.command == "font" and args.font_command == "build-table":
        return _cmd_font_build(args, cfg)
    parser.print_help()
    return 2
