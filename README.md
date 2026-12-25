# 超星学习通 (Chaoxing) 全功能只读 MCP

让支持 MCP 的 AI 客户端（如 Antigravity、Codex、Claude Desktop、DeepSeek Harness 等）通过 **stdio** 只读访问 [超星学习通](https://i.chaoxing.com) 课程体系：涵盖课程枚举与筛选、课程资料目录检索与归档下载、章节目录与章节内嵌课件/图文讲义提取、章节测验与错题导出、独立作业详情、已批阅试卷复盘、课程/全局通知以及跨课程待办截止时间汇总。

## 核心特性

- **19 个只读 MCP 工具 + 3 个内置 Prompts**：覆盖找课、拿课件、导题库、查作业、复盘已阅试卷、看通知、追 DDL 全场景。
- **全异步引擎与防爆上下文导出**：基于 `httpx.AsyncClient` 与 MCP `report_progress` 实时进度推送；大题库支持 `only_wrong` 错题筛选、分页以及直接导出 Markdown / JSON 落盘；全部工具声明 `ToolAnnotations`、Pydantic 参数约束与结构化 `error_code`。
- **双版本解析与 `font-cxsecret` 离线反混淆**：适配新版 `mooc2-ans` 与旧版 `mooc-ans` 资料、章节、测验、作业与考试页面；内置 `fontTools` 离线字形指纹解码器还原加密汉字，并自动提取章节卡片中的内嵌课件与图文正文。
- **严格只读安全边界**：
  - 严格校验 HTTPS 与允许域名白名单，拦截提交、删除、签到、退出及**未开考/开考入口**（`get_exam_detail` 仅放行明确已批阅/可查阅试卷，绝不触发开考计时）。
  - Cookie 仅从本地文件读取且按域隔离，绝不发送给第三方 CDN；工具与日志绝不返回 Cookie 明文。
  - 下载前校验相对子目录沙箱、体积上限（默认 512 MB）、前导字节伪 HTML 检测，原子落盘并返回 SHA256。

## 1. 安装

要求 **Python >= 3.11** 与 `uv`（或 `pip`）。

```bash
cd /path/to/chaoxing_mcp
uv sync --extra dev
```

全局安装可编辑 CLI（可选，便于随时执行 `chaoxing_mcp` 命令）：

```bash
uv tool install --editable --force .
```

或使用 `pip`：

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -e ".[dev]"
```

## 2. 登录与配置

推荐直接使用内置扫码登录（自动弹出窗口展示二维码并同步输出终端二维码，登录后自动关闭窗口并清理过期二维码，不触碰账号密码）：

```bash
uv run chaoxing_mcp login
```

> 无图形界面的 SSH/远程终端可加 `--no-window`；如需保留二维码图片可加 `--keep-qr`。

若已从浏览器导出 Cookie（支持 JSON 数组、Playwright storage state、Netscape `cookies.txt` 或 `Cookie:` 请求头），也可一键导入到 `.chaoxing/cookies.json`：

```bash
uv run chaoxing_mcp auth import path/to/cookies.txt
```

常用环境变量（`.env.example` 仅作参考，请写入客户端 `env` 或当前进程环境）：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `CHAOXING_COOKIE_FILE` | `<项目目录>/.chaoxing/cookies.json` | 本地登录 Cookie JSON 路径（支持自动检测变更并重载） |
| `CHAOXING_DOWNLOAD_DIR` | `<项目目录>/downloads` | 文件下载与题库 Markdown/JSON 导出根目录 |
| `CHAOXING_MAX_FILE_MB` | `512` | 单文件下载大小上限（MB） |
| `CHAOXING_REQUEST_DELAY_MS` | `250` | 批量扫描请求间隔（毫秒），降低风控风险 |
| `CHAOXING_FONT_TABLE` | `<项目目录>/.chaoxing/font_table.json`（若存在） | 离线 `font-cxsecret` 解码表 JSON（可用 `font build-table` 生成或使用通用 `table.json`） |
| `CHAOXING_FONT_FILE` | 空 | 本地参考 `.ttf` / `.ttc` 字体路径，用于离线实时比对还原混淆汉字 |
| `CHAOXING_EXTRA_DOMAINS` | 空 | 逗号分隔的附加合法文件主机或域名 |

## 3. 接入 MCP 客户端

参考 [mcp-config.example.json](mcp-config.example.json)（或直接运行 `chaoxing_mcp init --client antigravity` 生成当前机器的完整配置）：

```json
{
  "mcpServers": {
    "chaoxing_mcp": {
      "command": "/abs/path/to/chaoxing_mcp/.venv/bin/python",
      "args": ["-m", "chaoxing_mcp.server"],
      "env": {
        "CHAOXING_COOKIE_FILE": "/abs/path/to/chaoxing_mcp/.chaoxing/cookies.json",
        "CHAOXING_DOWNLOAD_DIR": "/abs/path/to/chaoxing_mcp/downloads"
      }
    }
  }
}
```

> 仍向后兼容旧入口 `["-m", "chaoxing_files.server"]`。

## 4. 工具一览（共 19 个）

### 基础与课程导航
| 工具名 | 说明 |
| --- | --- |
| `health_check` | 检查本地配置、Cookie 状态/过期时间与字体解码器就绪情况（不联网、不泄露凭据） |
| `list_courses` | 获取可访问课程（含教师、结课状态、角色、分组），支持 `keyword` 与 `include_ended` 筛选 |
| `list_course_chapters` | 获取课程章节目录（章/节层级、`chapter_id`、编号、标题与任务点状态） |
| `get_chapter_content` | 读取单个章节所有学习卡片的课件附件（含 `resource_id`）、图文讲义正文、图片与测验摘要 |

### 课件查找与下载
| 工具名 | 说明 |
| --- | --- |
| `list_course_materials` | 查看课程「资料」栏指定目录与分页 |
| `find_course_materials` | 递归展开课程「资料」全部子文件夹与分页，支持关键词搜索、进度推送与隐藏签名 URL |
| `find_course_chapter_files` | 扫描课程章节卡片，批量查找并注册嵌在章节正文中的 PPT/PDF/音视频 |
| `inspect_page` | 通用读取指定超星页面中的附件、图片、媒体与可继续浏览的目录/iframe 链接 |
| `resolve_object` | 将已知超星 `object_id` 注册为可下载资源 `resource_id` |
| `download_file` | 下载单个文件，支持 `subdir`、`preserve_structure` 按课程/目录归档及 `on_conflict`（`error`/`skip`/`rename`） |
| `download_files` | 按顺序批量下载最多 50 个资源并推送进度，逐项隔离错误并汇总结果 |

### 测验、作业与考试
| 工具名 | 说明 |
| --- | --- |
| `get_chapter_quizzes` | 只读提取单个章节内所有测验题目、选项、作答与解析，支持 `only_wrong` 错题筛选与离线字体解码 |
| `get_course_quizzes` | 遍历课程章节批量提取测验题库，支持 `only_wrong`、分页及直接导出 `markdown` / `json` 文件 |
| `list_course_assignments` | 列出课程独立「作业」列表（状态、得分、绝对/相对截止时间），支持按状态筛选 |
| `get_assignment_detail` | 只读查看单个作业的题目、作答、解析与内嵌附件，支持 `only_wrong` 与文件导出 |
| `list_course_exams` | 列出课程「考试」安排、得分与安全查阅标识（`can_view_paper`） |
| `get_exam_detail` | 严格只读复盘已批阅/可查阅试卷（对未开始、进行中或开考链接强制拒绝访问） |

### 通知与待办
| 工具名 | 说明 |
| --- | --- |
| `list_course_notices` | 获取指定课程公告或全局通知中心消息，并自动注册通知附件 |
| `list_upcoming_deadlines` | 跨在修课程汇总未来 N 天待完成作业与考试截止时间，按紧急度升序并单列无明确日期任务 |

### 内置 MCP Prompts（共 3 个）
| Prompt 名称 | 用途 |
| --- | --- |
| `review_course_quizzes` | 按章导出指定课程测验/错题为 Markdown 并生成复习重点总结 |
| `sync_course_materials` | 联合扫描「资料」栏与章节内嵌课件，按目录归档跳过重复文件下载 |
| `weekly_deadlines` | 汇总所有在修课程近期截止待办与公告变更提醒 |

## 5. CLI 使用示例

```bash
uv run chaoxing_mcp login             # 弹窗扫码登录并自动清理过期二维码
uv run chaoxing_mcp login --no-window # 无图形环境仅终端展示二维码
uv run chaoxing_mcp auth import cookies.txt
uv run chaoxing_mcp doctor --online
uv run chaoxing_mcp init --client antigravity
uv run chaoxing_mcp font build-table /path/to/SourceHanSansCN-Regular.ttf
```

## 6. 开发与测试

```bash
uv run ruff check .
uv run pytest -v
```

## 许可证

MITNC-1.1（MIT + No Capture，`LicenseRef-MITNC-1.1`）— 见 [LICENSE](LICENSE)。项目许可证适用于本项目代码，不授予第三方课程文件的复制或再分发权；请遵守学校、平台及资料权利人的使用要求。
