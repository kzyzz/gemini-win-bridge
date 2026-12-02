# gemini-win-bridge 实施计划 · 第 3 部分 · Task 29：PyInstaller 单文件打包、冒烟测试、GitHub Actions

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 产出 `gwb.exe`（单文件、控制台程序、manifest 声明 `longPathAware`）；用脚本对 exe 做冒烟（`--help`、`init`/`doctor`、stdio 握手、Code Mode、`serve`+`stop`）；GitHub Actions 在 `windows-latest` 跑全量测试 + 打包 + 冒烟，打 tag 时发布 `windows-x86_64` 产物。

**Spec:** 任务书 §3.9、W-08（长路径二选一：本实现选 manifest）、W-11；设计文档 §5.11。

**Files:** Create `packaging/gwb.spec`, `packaging/gwb.exe.manifest`, `scripts/build_exe.py`, `scripts/smoke_exe.py`, `.github/workflows/ci.yml`, `.gitignore`; Modify `pyproject.toml`（`[project.scripts] gwb = "gwb.cli:main"`、`__main__.py`）, `src/gwb/__main__.py`

### 入口：`src/gwb/__main__.py`

```python
import sys
from gwb.cli import main

sys.exit(main())
```

`pyproject.toml`：`[project.scripts] gwb = "gwb.cli:main"`；`main()` 返回 int，console_script 自动 `sys.exit`。exe 的入口模块就是 `gwb.__main__`，所以 `gwb.exe` 与 `python -m gwb` 走同一段代码（含 `--code-mode-worker` 重执行自身，Task 22b 已按 `sys.frozen` 分支）。

### `packaging/gwb.exe.manifest`

- 同时包含 PyInstaller 要求的 `trustInfo/security/requestedExecutionLevel level="asInvoker"`、`compatibility` 支持 Win10/11 GUID，以及 `<windowsSettings xmlns:ws2="http://schemas.microsoft.com/SMI/2016/WindowsSettings"><ws2:longPathAware>true</ws2:longPathAware></windowsSettings>`
- 文档（Task 30）说明：manifest 已声明 `longPathAware`；若系统未开启长路径（注册表 `LongPathsEnabled=0`），超过 260 字符的路径仍可能失败，给出开启方式

### `packaging/gwb.spec`

- `Analysis(['../src/gwb/__main__.py'], pathex=['../src'], hiddenimports=[...], datas=..., excludes=[])`
- `hiddenimports = collect_submodules("mcp") + collect_submodules("uvicorn") + collect_submodules("textual") + collect_submodules("starlette") + ["win32api", "win32con", "pywintypes", "pythoncom", "win32job"]`；`datas = collect_data_files("mcp") + collect_data_files("textual")`（textual 的 `.tcss` 主题文件与 textual 文本资源）
- `PYZ(a.pure)`；单文件：`EXE(pyz, a.scripts, a.binaries, a.datas, [], name="gwb", console=True, upx=False, manifest="gwb.exe.manifest")`，不调用 `COLLECT`
- `console=True`：stdio 模式需要真实 stdout；`upx=False`：避免杀软误报

### `scripts/build_exe.py`

- `uv run pyinstaller --clean --noconfirm packaging/gwb.spec`，产物 `dist/gwb.exe`；结束后用 `subprocess` 跑 `scripts/smoke_exe.py dist/gwb.exe`；退出码透传
- 打包前后各打印一次体积（MB），超过 80 MB 给警告（textual + mcp 的正常体积约 40–60 MB）

### `scripts/smoke_exe.py`

参数：exe 路径。临时目录 `GWB_CONFIG_DIR`，每步打印 `ok`/`FAIL`：

1. `--help` → 退出 0，输出含 `serve`、`stdio`、`init`
2. `init --workspace <tmp/ws> --connect local --language en --yes` → 0；`config.json` 存在；输出含 `/mcp`
3. `doctor` → 0；输出含 `OK`
4. stdio 握手：`Popen([exe, "stdio"])`，写 `initialize` → 响应含 `"gemini-win-bridge"`；`tools/list` → 含 `execute`
5. Code Mode（W-11）：写 `tools/call` `execute` `{"code": "print(6*7)", "yield_time_ms": 10000}` → 响应文本含 `[line 1] 42`（验证冻结包里工作进程重执行自身成功）；关闭 stdin → 进程 5 s 内退出
6. `serve`：`Popen([exe, "serve"])`，轮询 `server.pid`（上限 20 s），`http://127.0.0.1:<port>/healthz` 返回 `ok`；`[exe, "stop"]` → 0；进程退出
7. `status` → 退出 1 且含 `not running`

全部通过退出 0；任一步失败打印该步输出（截 2000 字符）并退出 1。

### `.github/workflows/ci.yml`

- 触发：`push`（main）、`pull_request`、tag `v*`
- 任务 `test`（`windows-latest`）：`astral-sh/setup-uv@v5` → `uv python install 3.12` → `uv sync --all-extras --dev` → `uv run pytest -q`（W-11：全部测试在 Windows 跑）
- 任务 `build`（`windows-latest`，needs test）：`uv sync` → `python scripts/build_exe.py` → `actions/upload-artifact@v4`（`dist/gwb.exe`，`if-no-files-found: error`）
- 任务 `release`（needs build，仅 tag）：先 `Copy-Item dist/gwb.exe dist/gwb-windows-x86_64.exe`，再 `softprops/action-gh-release@v2` 上传 `dist/gwb-windows-x86_64.exe`
- 冻结包里的工作进程需要 `sys.frozen` 分支已在 Task 22b 实现；CI 的 Code Mode 冒烟就是该项验证

### `.gitignore`

`__pycache__/ *.pyc .venv/ dist/ build/ *.spec.bak .pytest_cache/ *.egg-info/ .coverage htmlcov/`

### 测试场景（本任务不改 pytest，只验脚本）

- [ ] 本机：`uv run python scripts/build_exe.py` 成功，`dist/gwb.exe` 存在，冒烟 7 步全 `ok`
- [ ] `dist/gwb.exe --code-mode-worker` 在 stdin 给出协议头后行为与源码模式一致（由第 5 步间接验证）
- [ ] `mt.exe`/`sigcheck` 不可用时不做 manifest 校验；改为 `python -c "import pefile"` 不引入新依赖——用 `strings`-式扫描 exe 的 `.manifest` 资源：`b"longPathAware" in data`（exe 是单文件自解压，资源段在存根里，可直接 `open(exe,'rb').read()` 查找）

**手工验收（W-11，记入 Task 30）：** 在干净的 Windows 11（或新虚拟机/沙盒）下载 Release 的 `gwb-windows-x86_64.exe`，命令行启动成功。

**验收：** 本机 `build_exe.py` 成功且冒烟全绿；CI 两个任务在本仓库首次推送后通过（需用户推送后确认）。提交 `build: PyInstaller one-file exe, smoke tests and Windows CI`。
