# gemini-win-bridge 实施计划 · 第 1 部分：骨架、文件层、命令层（Task 1–12）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 搭起项目骨架（配置、i18n、路径、访问控制、运行时），实现全部文件类工具的底层函数与命令执行器（含进程树终止），全部带测试。

**Architecture:** `src/gwb` 分包：`files/`（路径、读写、搜索）、`runtime/`（会话、认领、审计）、`commands/`（shell 执行、任务、信号层）。本部分不碰 MCP 层，只提供被第 2 部分调用的函数。

**Tech Stack:** Python 3.12（uv）、pytest + pytest-asyncio（auto 模式）。

**Spec:** `docs/superpowers/specs/2026-12-02-gemini-win-bridge-design.md` §4、§5.0、§5.3–5.5、§5.7。

## Global Constraints

- 仓库 `D:\Projects\gemini-win-bridge`，包 `src/gwb`，配置目录 `%USERPROFILE%\.gemini-win-bridge`（`GWB_CONFIG_DIR` 覆盖），MIT。
- 运行时依赖只允许 `mcp>=2.3,<3`、`textual>=8.2.8`、`uvicorn`；开发依赖 `pytest`、`pytest-asyncio`、`pyinstaller`。不引 `psutil`。
- 限制值只从 `gwb/constants.py` 取；数值以设计 §5.0 为准，不得放宽。
- 绝对路径才放行；路径比较经 `resolve_real()`（大小写不敏感）。
- 信号相关调用只能出现在 `gwb/commands/signals.py`。
- 所有命令在 Git Bash 下以仓库根为工作目录运行；Python 一律 `uv run`。
- 默认不写注释；仅 why 非显然时写一行。
- 每个任务：先写测试 → 跑到失败 → 最小实现 → 跑到通过 → 提交。

## 文件结构

```
pyproject.toml  .gitignore  LICENSE
src/gwb/__init__.py  constants.py  config.py  single_instance.py
src/gwb/i18n/__init__.py  messages.py
src/gwb/files/__init__.py  paths.py  access.py  read.py  write.py  edit.py  search.py
src/gwb/runtime/__init__.py  claims.py  audit.py  session.py
src/gwb/commands/__init__.py  signals.py  tasks.py  runner.py  terminate.py
tests/conftest.py  tests/test_{constants,config,i18n,paths,access,runtime,read,write,edit,search,runner,terminate}.py
```

---

### Task 1: 项目脚手架与常量

**Files:** Create `pyproject.toml`, `.gitignore`, `LICENSE`, `src/gwb/__init__.py`, `src/gwb/constants.py`, `tests/conftest.py`（空）, `tests/test_constants.py`

**Interfaces:** Produces 模块 `gwb.constants`，名称与值如下（后续所有任务只引用这些名字）：

| 名称 | 值 |
|---|---|
| `APP_NAME` / `PACKAGE` / `SCOPE` | `"gemini-win-bridge"` / `"gwb"` / `"gemini-win-bridge"` |
| `DEFAULT_PORT` / `MAX_PORT_ATTEMPTS` | 7676 / 10 |
| `HOLD_MS_DEFAULT` / `HOLD_MS_MIN` / `HOLD_MS_MAX` | 45000 / 500 / 55000 |
| `WAIT_MS_DEFAULT` / `WAIT_MS_MIN` / `WAIT_MS_MAX` | 1000 / 500 / 10000 |
| `READ_MAX_LINES` / `READ_MAX_BYTES` / `READ_FILE_MAX_BYTES` | 800 / 46080 / 100 MiB |
| `IMAGE_MAX_BYTES` / `BINARY_SNIFF_BYTES` | 5 MiB / 8192 |
| `LIST_DIR_MAX` / `GREP_MAX_HITS` / `GREP_FILE_MAX_BYTES` / `GREP_LINE_MAX_CHARS` / `FIND_MAX_HITS` | 500 / 100 / 10 MiB / 240 / 100 |
| `CMD_OUTPUT_MAX_BYTES` / `TASKS_KEEP` | 10240 / 20 |
| `AUDIT_MAX` / `AUDIT_ARG_CHARS` / `AUDIT_OUT_CHARS` | 200 / 500 / 1500 |
| `CODEMODE_MAX_CALLS` / `CODEMODE_MAX_CONCURRENT` / `CODEMODE_TIMEOUT_S` | 64 / 6 / 120 |
| `CODEMODE_KEEP` / `CODEMODE_LOG_MAX` / `CODEMODE_LOG_CHARS` / `CODEMODE_OUTPUT_BYTES` | 32 / 200 / 2000 / 10 MiB |
| `APPROVAL_TTL_S` / `APPROVAL_MAX` / `SESSION_IDLE_S` | 300 / 64 / 7200 |
| `PARSE_MAX_DEPTH` / `BRACE_MAX` | 4 / 64 |
| `SKIP_DIRS` | `frozenset({".git","node_modules",".venv","__pycache__","dist"})` |
| `SHELLS` | `("git-bash","powershell","cmd")` |

**pyproject.toml 要点：** `requires-python = ">=3.12"`；`[project.scripts] gwb = "gwb.cli:main"`（`cli.py` 第 3 部分创建，此时尚不存在，`uv sync` 不校验入口）；`[dependency-groups] dev = ["pytest>=8", "pytest-asyncio>=0.23", "pyinstaller>=6"]`；hatchling 后端，`packages = ["src/gwb"]`；`[tool.pytest.ini_options] testpaths=["tests"]`，`asyncio_mode="auto"`。

**测试场景（`tests/test_constants.py`）：**
- 逐项断言上表数值（一条测试，按行分组）。

**实现要点：**
- `.gitignore`：`.venv/ __pycache__/ *.pyc dist/ build/ .pytest_cache/`。
- `LICENSE`：MIT，`Copyright (c) 2026 syen`。
- `src/gwb/__init__.py`：`__version__ = "0.1.0"`。
- 环境：`cd /d/Projects/gemini-win-bridge && uv python pin 3.12 && uv sync`。

**验收：** `uv run pytest -q` → `1 passed`。提交 `chore: scaffold project with constants`。

---

### Task 2: 配置加载

**Files:** Create `src/gwb/config.py`, `src/gwb/files/__init__.py`（空）, `src/gwb/files/paths.py`（仅 `is_absolute`）, `tests/test_config.py`

**Interfaces — Produces:**
- `class ConfigError(Exception)`
- `@dataclass class Config`：字段 `connect: str="local"`, `listen_port: int=DEFAULT_PORT`, `listen_host: str|None=None`, `public_base_url: str|None=None`, `hold_ms: int=HOLD_MS_DEFAULT`, `workspace: list[str]=[home]`, `language: str=<按系统区域推导的 "zh"/"en">`, `shell: str="git-bash"`；方法 `bind_host() -> str`（显式 `listen_host` 优先；否则 public→`0.0.0.0`，其余→`127.0.0.1`）、`is_remote() -> bool`（`connect != "local"`）、`to_json() -> dict`（键名用 JSON 名）
- `config_dir() -> Path`（`GWB_CONFIG_DIR` 优先）、`config_path() -> Path`（`config_dir()/config.json`）、`secure_dir(path: Path) -> None`（Windows 用 `icacls /inheritance:r /grant:r "<USER>:(OI)(CI)F"`，非 Windows `chmod 700`）
- `parse_config(data: dict) -> Config`（非法即 `ConfigError`）、`load_config() -> Config|None`、`save_config(cfg) -> None`（先 `secure_dir`）、`set_config_value(key: str, value: str) -> Config`（`listenPort`/`holdMs` 转 int；返回并保存）

**JSON 键名：** `connect, listenPort, listenHost, publicBaseUrl, holdMs, workspace, language, shell`。

**校验规则：** `connect ∈ {local,tailscale,cloudflare,public}`；`1 ≤ listenPort ≤ 65535`；`public` 模式必须给 `publicBaseUrl`，且必须以 `https://` 开头；`HOLD_MS_MIN ≤ holdMs ≤ HOLD_MS_MAX`；`workspace` 可为字符串或列表，每项必须是绝对路径，列表不能为空；`shell ∈ SHELLS`。

**测试场景（fixture：`monkeypatch.setenv("GWB_CONFIG_DIR", tmp/cfg)`）：**
- 默认值：`{"workspace":[abs]}` → `connect=local, port=7676, hold_ms=45000, shell=git-bash, bind_host=127.0.0.1, is_remote=False`
- 多根 + public：`workspace` 列表原样保留；`bind_host=0.0.0.0`；`is_remote=True`
- 非法输入各抛 `ConfigError`：`connect=nope`、`listenPort=0`、`listenPort=70000`、`holdMs=100`、`holdMs=60000`、`connect=public` 无 url、`tailscale` + `http://` url、`shell=zsh`、`workspace=["relative/path"]`、`workspace=[]`
- 保存后加载：`listenPort=7700` 回读一致
- `set_config_value("shell","cmd")` 与 `set_config_value("listenPort","7801")` 生效并落盘
- `parse_config({}).workspace == [str(Path.home())]`

**实现要点：**
- `paths.is_absolute(p)`：`re.match(r"^[A-Za-z]:[\\/]", p)` 或以 `\\`/`//` 开头。
- 区域推导：`reg query "HKCU\Control Panel\International" /v LocaleName` 输出含 `zh-` 则 `zh`，否则 `en`；超时/异常回落 `en`。

**验收：** `uv run pytest tests/test_config.py -q` 全绿。提交 `feat: config loading with validation`。

---

### Task 3: 国际化文案

**Files:** Create `src/gwb/i18n/__init__.py`, `src/gwb/i18n/messages.py`, `tests/test_i18n.py`

**Interfaces — Produces:**
- `MESSAGES: dict[str, dict[str, str]]`，键 `"en"`、`"zh"`，两表键集合相同
- `t(key: str, lang: str = "en", **kw) -> str`：缺失键返回键名；缺占位参数返回未格式化原文

**键集合（固定，后续任务只引用）：** `cli.no_config cli.tty_only cli.already_running cli.stopped cli.not_running serve.listening serve.tunnel_url serve.funnel_off serve.port_taken serve.all_ports_busy serve.hostname_binding serve.register_steps doctor.ok doctor.fail doctor.git_bash_missing doctor.tailscale_missing doctor.cloudflare_missing doctor.port_busy doctor.workspace_missing doctor.python_old doctor.no_password web.title web.login_title web.login_bad web.login_throttled web.approve web.deny web.kill web.pending web.running web.activity web.no_password_yet tui.wizard_title tui.fallback tool.path_outside tool.path_sensitive tool.path_relative tool.not_utf8 tool.readonly tool.claimed tool.dangerous tool.no_approval tool.call_limit tool.output_limit tool.unknown tool.encoded_bad`

**带占位符的键：** `serve.listening{host,port,url}`、`serve.port_taken{port,next}`、`serve.all_ports_busy{start,end}`、`serve.tunnel_url{url}`、`cli.already_running{pid}`、`tool.claimed{path,session}`、`tool.dangerous{reason,url,id}`、`tool.call_limit{limit}`。其余无占位。文案要求直接可执行、无感叹号；`tool.dangerous` 必须写明「同一命令 + `Confirm=true` 重试」。

**测试场景：**
- `set(MESSAGES["zh"]) == set(MESSAGES["en"])` 且数量 ≥ 45
- `t("missing.key","zh") == "missing.key"`
- `t("serve.listening","en",host=...,port=7676,url=...)` 含 `7676` 且不含 `{`

**验收：** 全绿。提交 `feat: i18n message catalog`。

---

### Task 4: 路径原语（W-04, W-08, W-13）

**Files:** Modify `src/gwb/files/paths.py`, Create `tests/test_paths.py`

**Interfaces — Produces:**
- `class PathError(Exception)`
- `is_absolute(p: str) -> bool`（盘符、正反斜杠、UNC、`\\?\`）
- `long_path(p: str) -> str`：长度 ≥ 240 时加前缀；UNC → `\\?\UNC\server\share`；已有前缀原样返回
- `strip_long(p: str) -> str`：去掉 `\\?\` / `\\?\UNC\`（后者还原为 `\\`）
- `resolve_real(p) -> str`：`realpath(long_path(p))` → `strip_long` → `normpath` → `normcase`
- `is_within(child: str, parent: str) -> bool`：相等，或 `child` 以 `parent.rstrip("\\") + "\\"` 开头（两侧均须已 `resolve_real`）

**测试场景：**
- `E:\Trading\x`、`E:/Trading/x`、`\\server\share\x`、`\\?\C:\x` 为绝对；`x/y`、`./a`、`..\a`、`~`、`""` 不是
- `resolve_real(tmp/A) == resolve_real(tmp/a)`
- 30 层长目录（路径 > 260）：`open(long_path(...))` 写读成功；`strip_long(long_path(p)) == p`；`long_path(r"\\srv\share\x").startswith("\\\\?\\UNC\\")`
- `is_within("c:\\a\\b","c:\\a")`、`is_within("c:\\a","c:\\a")` 为真；`is_within("c:\\ab","c:\\a")`、`is_within("c:\\","c:\\a")` 为假
- 8.3 短名：`GetShortPathNameW` 取短名，`resolve_real(短名) == resolve_real(长名)`；若短名==长名（卷禁用 8.3）则 `pytest.skip`
- subst 盘符：找一个空闲盘符 `subst X: tmp`，`resolve_real("X:\\x.txt") == resolve_real(tmp/x.txt)`；结束 `subst X: /d`；`subst` 失败则 skip

**实现要点：** `realpath` 在路径不存在时也能归一化（`strict=False`），不要先判存在。

**验收：** 全绿（8.3/subst 真跑，仅环境不支持时 skip）。提交 `feat: path primitives with long-path, 8.3 and subst handling`。

---

### Task 5: 访问控制（白名单 + 黑名单）

**Files:** Create `src/gwb/files/access.py`, `tests/test_access.py`, Modify `tests/conftest.py`

**Interfaces:**
- Consumes：`paths.PathError / is_absolute / is_within / resolve_real`
- Produces `sensitive_paths(config_dir: Path | None) -> list[str]`：`%USERPROFILE%` 下 `POSIX_SENSITIVE` 各项 + `%APPDATA%\Microsoft\Credentials` + `%LOCALAPPDATA%\Microsoft\Credentials` + `config_dir`（非 None 时）
- `POSIX_SENSITIVE = (".ssh",".gnupg",".aws",".kube",".docker",".gemini",".azure",".password-store",".config/gh",".config/gcloud",".config/configstore",".config/op",".local/share/keyrings",".netrc",".git-credentials",".pypirc",".npmrc")`
- `class PathGuard(roots: list[str], sensitive: list[str])`：`roots` 属性为已 resolve 列表；`resolve_read(raw: str) -> str` 与 `resolve_write(raw: str) -> str`（同一实现，返回真实路径，失败抛 `PathError`）；`is_hidden(real: str) -> bool`（是否落在敏感路径内）
- conftest fixtures：`ws`（`tmp_path/ws`，已建）、`guard`（根 `[ws]`，敏感清单 `sensitive_paths(tmp_path/"cfg")`）

**判定顺序（`_resolve`）：** 非绝对 → `PathError`；`real = resolve_real(raw)`，`raw_n = normcase(normpath(raw))`；任一敏感路径 `s` 满足 `is_within(raw_n, s) or is_within(real, s)` → `PathError("path is in a protected location")`；`real` 不落在任一根内 → `PathError("path is outside the workspace roots")`；否则返回 `real`。

**测试场景：**
- 根内文件 resolve 成功且 `endswith("ws\\a.txt")`；根外、相对路径、敏感目录下文件均抛错；根目录本身 `is_hidden` 为假
- `ws/../../secret/k` 抛错（`..` 绕过）
- `ws/link` 符号链接指向根外 `secret`：`resolve_read("ws/link/k")` 抛错，`is_hidden("ws/link")` 为真；无符号链接权限则 skip
- 多根 + 大小写：`PathGuard([str(Alpha).upper(), ws2], [])`，`resolve_read(Alpha/f) == resolve_read(Alpha/F)`
- `sensitive_paths` 内容：含配置目录、任务书 17 条 POSIX 映射、Roaming/Local 两处 Credentials（比较时全部 `lower()`）

**验收：** 全绿。提交 `feat: workspace whitelist and sensitive path blacklist`。

---

### Task 6: 运行时（会话、认领、审计）

**Files:** Create `src/gwb/runtime/__init__.py`（空）, `claims.py`, `audit.py`, `session.py`, `src/gwb/commands/__init__.py`（空）, `src/gwb/commands/tasks.py`, `tests/test_runtime.py`

**Interfaces — Produces:**
- `commands/tasks.py`：`new_id() -> str`（`"t-" + secrets.token_hex(3)`）；`@dataclass Task(id, session_id, command, daemon, proc, started, status="running", output="", exit_code=None, finished=None, truncated=False, killed=False, reader=None)`；`class TaskRegistry(keep: int = TASKS_KEEP)`：`add(task)`、`get(id) -> Task|None`、`running() -> list[Task]`、`finish(task)`（按 `finished` 升序只保留最近 `keep` 个已完成任务）。每个会话一个 `TaskRegistry`（任务书：每会话保留 20 个已完成任务）。
- `claims.py`：`class Claims`，`paths: set[str]`；`claim(path: str) -> None`（存 `resolve_real`）；`conflict(path: str) -> bool`（对每个已认领 `q`：`is_within(p,q) or is_within(q,p)`）
- `audit.py`：`class AuditLog(max_entries: int)`；`add(session_id, tool, args, ok, result) -> None`（`args` 经 `json.dumps(..., default=str)` 截 `AUDIT_ARG_CHARS`，`result` 经 `str()` 截 `AUDIT_OUT_CHARS`，存 `{ts, session, tool, args, ok, result}` 于 `deque(maxlen)`）；`recent(n: int = 50) -> list[dict]`（最新在后）
- `session.py`：`current_session_id() -> str`（ContextVar，默认 `"stateless"`）、`bind_session(sid: str) -> Token`、`reset_session(tok) -> None`；`@dataclass class Session(id: str, claims: Claims = field(default_factory=Claims), last_active: float = field(default_factory=time.time), tasks: TaskRegistry = field(default_factory=TaskRegistry))`；`class SessionStore(idle_s: int)`：`get(sid) -> Session`（不存在则创建；每次 `get` 刷新 `last_active`）、`touch(sid)`、`all() -> list[Session]`、`cleanup(now: float, is_busy: Callable[[Session], bool] | None = None) -> int`（删除 `now - last_active > idle_s` 且非 busy 的会话，返回删除数）

**测试场景：**
- 认领 `C:\ws\src\app.py` 后：`c:\ws\src\app.py`、`C:\ws\src`、`C:\ws` 冲突；`C:\ws\other.py`、`C:\WS\src\app.py.bak` 不冲突
- 审计：`AuditLog(5)` 加 8 条，`recent()` 恰 5 条；`args` 长度 500、`result` 长度 1500
- 会话：`SessionStore(7200)`，`get("A")`、`get("B")` 后 `cleanup(now+7201)` 返回 2 且 `all()==[]`；`get("C")` 后 `cleanup(now+100, is_busy=lambda s: False)` 返回 0；`cleanup(now+8000, is_busy=lambda s: True)` 返回 0
- ContextVar：`bind_session("sess-1")` 后读到 `"sess-1"`，`reset` 后回 `"stateless"`
- 任务表：`TaskRegistry(keep=2)` 加 5 个已完成任务（`finished` 递增），剩余 id 为最新 2 个；`get("t-unknown")` 为 `None`；`new_id()` 两次不同

**验收：** 全绿。提交 `feat: session store, claims, audit log and task registry`。

---

## 阶段 1：文件类工具

### Task 7: read_file

**Files:** Create `src/gwb/files/read.py`, `tests/test_read.py`

**Interfaces — Produces:**
- `sniff_image(head: bytes) -> str | None`：PNG `89 50 4E 47 0D 0A 1A 0A`、JPEG `FF D8 FF`、GIF87a/GIF89a、WebP（`RIFF` 且 `head[8:12]==b"WEBP"`），否则 `None`
- `read_file(path: str, start_line: int | None, end_line: int | None, byte_offset: int) -> list[dict]`（`path` 已是真实路径；`byte_offset` 默认由调用方传 0）
- 内容块：`{"type":"text","text":str}` 或 `{"type":"image","data":<b64>,"mimeType":str}`

**行为：**
- 参数校验：`start_line/end_line` 给出时 ≥ 1；两者都给出时 `start_line ≤ end_line`；`byte_offset ≥ 0`。违反抛 `PathError`
- `os.stat`：目录 → `PathError("path is a directory")`；非 `S_ISREG` → `PathError`；大小 > `READ_FILE_MAX_BYTES` → `PathError`
- 读前 `BINARY_SNIFF_BYTES`：含 `NUL` → 若是图片且 `size - byte_offset ≤ IMAGE_MAX_BYTES`，整文件内联为 image 块 + `[image <mime>, <n> bytes]` 文本块；否则只返回 `[binary file, <size> bytes]`
- 文本：按二进制逐行读，行尾去 `\r\n`，`decode("utf-8","replace")`，输出 `f"{n}\t{line}"`（`n` 从 1 起、含跳过的行）；跳过 `n < start_line`；`n > end_line` 即停；累计行数达 `READ_MAX_LINES` 或累计字节达 `READ_MAX_BYTES` 即停；停止时追加文本块 `[truncated; continue with StartLine=<n+1> or ByteOffset=<byte_offset + 已消费字节数>]`
- 行之间 `"\n".join`（无末尾换行）

**测试场景：**
- `"one\ntwo\nthree\n"` → 恰一块 `1\tone\n2\ttwo\n3\tthree`
- `(2,2,0)` → `2\tbeta`；`(None,None,6)` 文本以 `2\tbeta` 开头；`(0,2,0)`、`(3,2,0)`、`(None,None,-1)` 抛错
- 1000 行文件：首块 `"\n"` 计数 799，第二块含 `StartLine=801`
- `b"\x00\x01\x02"*10` → 文本含 `binary`
- 32 字节 PNG（正确 magic）→ 首块为 `{"type":"image","data":b64,"mimeType":"image/png"}`
- 内容为文本但扩展名 `.png` → 文本含 `binary`（magic 校验）
- 目录 → 抛错
- 300 个 `x` + 换行：首块字节 ≤ 46080，第二块含 `ByteOffset=`

**实现要点：** 先 `seek(byte_offset)` 读头，再 `seek` 回去逐行读；截断提示里的字节数按实际消费计算。

**验收：** 全绿。提交 `feat: read_file with line numbering, limits, binary and image detection`。

---

### Task 8: write_file 原子写（W-05, W-06）

**Files:** Create `src/gwb/files/write.py`, `tests/test_write.py`

**Interfaces — Produces:**
- `is_readonly(path: str) -> bool`：Windows 看 `st_file_attributes & 0x1`；其他平台 `not mode & 0o200`
- `atomic_write(path: str, data: bytes) -> None`：同目录 `.{name}.{8 hex}.tmp` → 写 → `flush` + `fsync` → 若目标存在则 `shutil.copymode`（best-effort，忽略 `OSError`）→ `os.replace`；任何 `OSError` 转 `PathError`；`finally` 清理临时文件
- `write_file(path: str, content: str, overwrite: bool, append: bool) -> str`：返回描述文本

**行为顺序：** `overwrite and append` → `PathError("Overwrite and Append are mutually exclusive")`；`makedirs(dirname)`；已存在且两者皆 false → `PathError("file exists; set Overwrite=true to replace it")`；已存在且 `overwrite` 且只读 → `PathError("file is read-only; refusing to overwrite")`；`append` → 追加路径；否则 `atomic_write`。
**追加（W-05）：** `os.open(p, O_WRONLY|O_APPEND|O_CREAT|O_BINARY)`；`lseek(-1, SEEK_END)` 后 `read(1)`（空文件时 `OSError`，忽略）；最后一字节非 `b"\n"` 则先写 `b"\n"`；再写内容；`finally close`。

**测试场景：**
- 新建含父目录；再次不带 `Overwrite` → 抛错，内容不变
- `Overwrite=True, Append=True` → 抛错；`overwrite` 覆盖；`append` 拼接
- 文件 `b"no newline"` 追加 `"next"` → `b"no newline\nnext"`
- 只读文件覆盖 → 抛错；内容保持；目录下无 `.ro.txt.*.tmp`（结束恢复可写）
- `link` 符号链接指向 `t.txt`，`atomic_write(resolve_real(link), ...)` 后 `t.txt` 内容更新且 `link` 仍为符号链接（无权限则 skip）

**验收：** 全绿。提交 `feat: atomic write_file with append and read-only protection`。

---

### Task 9: edit_file（W-07）

**Files:** Create `src/gwb/files/edit.py`, `tests/test_edit.py`

**Interfaces:** Consumes `write.atomic_write`。Produces `edit_file(path: str, target: str, replacement: str, replace_all: bool) -> str`

**算法：**
1. 读原始字节；`has_bom = startswith(b"\xef\xbb\xbf")`，去掉 BOM 得 `body`
2. `body.decode("utf-8")` 严格；失败 → `PathError("file is not valid UTF-8; edit refused to avoid corruption")`，不写文件
3. `crlf = "\r\n" in text`；`norm = text.replace("\r\n","\n")`；`target`/`replacement` 同样归一化
4. `n = norm.count(t)`：0 → `PathError("Target not found in file")`；>1 且非 `replace_all` → `PathError(f"Target matches {n} times; add surrounding context or set ReplaceAll=true")`
5. 替换（全部或 1 处）；`crlf` 时 `replace("\n","\r\n")`；前置换回 BOM；`atomic_write`
6. 返回 `f"replaced {n if replace_all else 1} occurrence(s) in {path}"`

**测试场景（全部逐字节比对）：**
- LF 文件替换单行，替换文本含换行 → `aaa\nX\nY\nccc\n`
- CRLF 文件 `aaa\r\nbbb\r\nccc\r\n`，替换 `"bbb"→"X\nY"` → `aaa\r\nX\r\nY\r\nccc\r\n`
- CRLF 文件、Target 用 LF 书写 `"aaa\nbbb"` → `Q\r\nccc\r\n`
- BOM + 中文：`b"\xef\xbb\xbf"+"中文\n第二行\n"`，`第二行→替换行` → BOM 保留、字节精确
- 目标匹配 2 次：`replace_all=False` 抛错；`True` 后两处都替换
- GBK 文件 `"中文".encode("gbk")`：抛错且字节不变
- 目标不存在：抛错

**验收：** 全绿。提交 `feat: edit_file with strict UTF-8, BOM and CRLF preservation`。

---

### Task 10: list_dir / grep_search / find_by_name

**Files:** Create `src/gwb/files/search.py`, `tests/test_search.py`

**Interfaces:** Consumes `PathGuard`。Produces:
- `list_dir(guard: PathGuard, path: str) -> str`：`resolve_read` 后 `scandir`；跳过 `guard.is_hidden(resolve_real(e.path))` 的条目；目录名加 `/`；按名称小写排序；超 `LIST_DIR_MAX` 截断并追加 `[truncated at 500 entries]`；非目录抛 `ValueError`
- `grep_search(guard, root: str, query: str, case_insensitive: bool, is_regex: bool) -> str`：递归；每行命中格式 `f"{file}:{lineno}:{line[:240]}"`；达 `GREP_MAX_HITS` 追加 `[truncated at 100 hits]`；无命中返回 `""`
- `find_by_name(guard, root: str, pattern: str) -> str`：每行一个路径；达 `FIND_MAX_HITS` 追加 `[truncated at 100 hits]`

**共享规则：**
- 目录遍历 `os.walk(long_path(root), followlinks=False)`，`dirnames[:]` 过滤 `SKIP_DIRS` 与 `guard.is_hidden(resolve_real(dirpath/d))`
- 文件层也过滤 `is_hidden`
- grep：文件 > `GREP_FILE_MAX_BYTES` 跳过；前 8192 字节含 `NUL` 跳过；行按二进制读、去 `\r\n`、`decode("utf-8","replace")`；`is_regex` 为 false 时 `re.escape(query)`；`re.IGNORECASE` 仅 `case_insensitive`；`OSError` 读失败跳过
- find：pattern 含 `/`、`\` 或 `**` 时用 `PureWindowsPath(rel).full_match(pattern)`（大小写不敏感）；否则 `fnmatch.fnmatchcase(name, pattern)`（大小写敏感）

**测试场景（fixture `tree`：`ws/src/a.py`=`alpha\nfoo bar\n`、`ws/src/b.TS`=`FOO\n`、`ws/node_modules/x/c.js`=`foo\n`、`ws/d.txt`=`b"foo\x00bar\n"`）：**
- `list_dir` 输出含 `src/`、`node_modules/`、`d.txt`
- grep `"foo"` 大小写敏感、非正则：恰 1 行且以 `src\\a.py:2:foo bar` 结尾；大小写不敏感输出含 `b.TS`；正则 `"f.o"` 命中 `foo bar`；无命中 `""`
- find `"*.py"` 以 `a.py` 结尾；`"src/**/*.ts"` 含 `b.TS` 不含 `a.py`；无命中 `""`
- grep 根在 `guard` 外 → 抛错（任意异常）

**验收：** 全绿。提交 `feat: list_dir, grep_search and find_by_name`。

---

## 阶段 2：命令层

### Task 11: shell 解析、任务注册表与执行器（W-01）

**Files:** Create `src/gwb/commands/signals.py`, `src/gwb/commands/runner.py`, `src/gwb/single_instance.py`（仅 `is_pid_alive`）, `tests/test_runner.py`

**Interfaces — Produces:**
- `signals.py`（全仓库唯一允许出现 `signal` 调用的模块）：`graceful_event() -> int`（Windows `signal.CTRL_BREAK_EVENT`，其他 `SIGTERM`）；`send_graceful(proc) -> bool`（`proc.send_signal`，捕获 `ValueError/OSError` 返回 False）；`hard_kill(proc) -> None`
- `runner.py`：`find_git_bash() -> str|None`（依次：`C:\Program Files\Git\bin\bash.exe`、x86 路径、`which("git")` 的 `..\bin\bash.exe`、`which("bash")` 但排除路径含 `system32`/`windowsapps`）；`resolve_shell(shell) -> list[str]|None`（`git-bash`→`[bash,"-c"]`；`powershell`→`[pwsh 或 powershell,"-NoProfile","-NonInteractive","-Command"]`；`cmd`→`[cmd,"/d","/c"]`）；`creationflags(daemon: bool) -> int`（Windows：`CREATE_NEW_PROCESS_GROUP`，daemon 再 `| DETACHED_PROCESS`；其他平台 0）；`async start(registry, session_id, command, shell, daemon, cwd) -> Task`；`async wait(task, ms) -> bool`；`send_input(task, data: str) -> None`
- `single_instance.is_pid_alive(pid: int) -> bool`（Windows：`OpenProcess(0x1000)` + `WaitForSingleObject(h,0)==0x102`；其他平台 `os.kill(pid,0)`）

**start 要点：** `asyncio.create_subprocess_exec(*argv, command, cwd=cwd, stdin=PIPE, stdout=PIPE, stderr=STDOUT, creationflags=..., env=os.environ|{"PYTHONIOENCODING":"utf-8"})`；创建 `Task` 并 `registry.add`；`task.reader = create_task(_drain(task))`。
**_drain 要点：** 循环 `read(4096)` 累积到 `CMD_OUTPUT_MAX_BYTES`，超出置 `truncated`；EOF 后 `output = buf.decode("utf-8","replace")` + 截断标记行；`await proc.wait()`；`status = "killed" if killed else ("done" if code==0 else "failed")`；`exit_code`（killed 时 None）、`finished`；`registry.finish(task)`。
**wait：** `wait_for(shield(task.reader), ms/1000)`，超时返回 False。
**send_input：** stdin 关闭则抛 `ValueError`；否则写入 `data + "\n"` 并调度 `drain()`。

**测试场景：**
- `git-bash` 执行 `echo hello && pwd`：`wait(10000)` 为真、输出含 `hello`、`status=="done"`
- 循环输出超 10240 字节：`truncated` 为真且 `len(output.encode())` ≤ 10240 + 标记行长度（断言用 `<= 10240 + 64`）
- `sleep 2`：`wait(500)` 为假且 `running`；`wait(10000)` 为真
- `read v; echo got:$v`，0.5 秒后 `send_input("hi")`，输出含 `got:hi`
- `powershell` `Write-Output ps-ok`、`cmd` `echo cmd-ok` 各输出含期望（找不到 shell 则 skip）
- （守护进程树终止场景放 Task 12 的测试）

**信号引用检查（W-03）：** `git grep -n "signal" -- src/gwb` 仅命中 `commands/signals.py` 及对其的 `import`。

**验收：** `uv run pytest tests/test_runner.py -q` 全绿；grep 检查通过。提交 `feat: shell runner, task registry and signal layer`。

---

### Task 12: 进程树终止（W-02）

**Files:** Create `src/gwb/commands/terminate.py`, `tests/test_terminate.py`

**Interfaces:** Consumes `signals.send_graceful / hard_kill`、`single_instance.is_pid_alive`、`runner.start`。Produces `async terminate_tree(proc, *, can_signal: bool) -> None`

**算法（设计 §5.3）：**
1. `can_signal and send_graceful(proc)` 为真 → `wait_for(proc.wait(), 3)`，超时忽略
2. `proc.poll() is None` → Windows 执行 `taskkill /PID <pid> /T /F`（输出到 DEVNULL）并等待；其他平台 `hard_kill`
3. 仍存活 → `hard_kill`（最后兜底）
4. `wait_for(proc.wait(), 5)`，超时忽略

**测试场景：**
- 非守护进程：命令 `bash -c 'sleep 30 & echo $(cat /proc/$!/winpid) > "<tmp>/gc.pid"; wait'`，等 `gc.pid` 出现后取孙进程 winpid；`task.killed=True`；`terminate_tree(task.proc, can_signal=False)`；断言 `proc.poll() is not None` 且 `is_pid_alive(孙进程)` 为假
- 守护进程（`daemon=True`，detached 无控制台）：同样命令，同样断言（验证 CTRL_BREAK 不适用时直接走 taskkill）
- 取消运行中进程后 `_drain` 正常结束，`status=="killed"`

**验收：** `uv run pytest tests/test_terminate.py tests/test_runner.py -q` 全绿。提交 `feat: cross-platform process tree termination`。

---

**第 1 部分完成标准：** `uv run pytest -q` 全绿；`git grep -n "signal" -- src/gwb` 仅命中 `signals.py`；Task 1–12 各一次提交。
