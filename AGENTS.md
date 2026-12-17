# `chaoxing_mcp` 工程规范

## 目录分工
- `src/chaoxing_mcp/` & `src/chaoxing_files/`：只读超星学习通 MCP 服务（`server.py`）与课程文件下载/字体解码模块。
- `tests/`：`test_auth_cli.py`、`test_chapters.py`、`test_exporter_and_progress.py`、`test_files.py`、`test_font_decoder.py`、`test_materials.py`、`test_protocol.py`、`test_v05_features.py`。

## 核心约束
- **严格只读安全边界**：仅提供课程、章节、资料、测验/作业/通知只读访问，严禁添加自动刷课、代交作业或修改服务端状态的功能。
- **凭据与下载目录**：Cookie 存放在 `.chaoxing/cookies.json`，下载文件在 `downloads/`（均不入 Git）；日志与返回值严禁打印 Cookie 或敏感鉴权头。

## 验证与提交
- 运行测试：`.venv/bin/python -m pytest`（或 `uv run pytest`）。
- 提交信息遵循中文 Conventional Commits。
