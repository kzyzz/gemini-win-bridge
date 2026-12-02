# gemini-win-bridge 实施计划 · 第 2b 部分 · Task 18：调度器与文件/搜索/信息工具

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建 MCP 层与底层之间的调度器（审计、错误归一、会话绑定）并实现 7 个只读/写入工具：`read_file`、`write_file`、`edit_file`、`list_dir`、`grep_search`、`find_by_name`、`server_info`。

**Architecture:** 所有工具调用（HTTP、stdio、Code Mode）都经过 `Dispatcher.call()`；Code Mode 子进程的工具回调也走它（同一会话身份，白名单/黑名单/认领/审计自动复用）。

**Spec:** 设计文档 §4 数据流、§5.7 认领；任务书 §2.2、§2.3、§2.6.4。

**Files:** Create `src/gwb/context.py`, `src/gwb/tools/__init__.py`（空）, `src/gwb/tools/dispatcher.py`, `src/gwb/tools/file_tools.py`, `src/gwb/tools/search_tools.py`, `src/gwb/tools/info_tools.py`, `tests/test_tools_files.py`

**先决修改（第 1 部分）：** `commands/tasks.py` 的 `Task` 增加字段 `summary: str = ""`；`runner.start(registry, session_id, command, shell, daemon, cwd, summary="")` 原样存入。本任务开工前先改并在 `tests/test_runtime.py` 加一行断言。

### 接口：`src/gwb/context.py`

```python
@dataclass
class AppContext:
    config: Config
    guard: PathGuard
    sessions: SessionStore
    audit: AuditLog
    approvals: Approvals
    lang: str
    dangerous_ok: bool = True        # stdio 模式为 False
    web_base: str = "http://127.0.0.1:7676/web"   # 提示给模型的审批页地址
    public_url: str | None = None    # 公网 MCP 地址（远程模式）
    executions: object | None = None  # ExecutionManager，Task 22 注入

    def session(self) -> Session: ...
```

### 接口：`src/gwb/tools/dispatcher.py`

- `Handler = Callable[[AppContext, dict], Awaitable[list[dict]]]`
- `class ToolError(Exception)`；`text(s: str) -> dict` → `{"type": "text", "text": s}`
- 参数读取：`req(args, key) -> str`（缺失或非字符串/非数字 → `ToolError(f"<key> is required")`）；`opt_int(args, key, default)`（接受 int 或纯数字字符串，否则 `ToolError(f"<key> must be an integer")`）；`opt_bool(args, key, default)`（接受 bool，或 `"true"/"false"` 字符串）
- `class Dispatcher`：`__init__(ctx: AppContext, handlers: dict[str, Handler])`；`tool_names() -> list[str]`（字典键顺序）；`async call(name: str, args: dict | None, session_id: str | None = None) -> tuple[list[dict], bool]`

**call 约定：**
1. `session_id` 非空时 `bind_session(session_id)`，`finally` 中 `reset_session`；否则用当前上下文会话。
2. 未知工具 → 审计 + `([text(t("tool.unknown", lang))], True)`。
3. 调用 handler；`ToolError`/`PathError`/`ValueError`/`ConfigError` → 审计（ok=False）+ `([text(str(e))], True)`；其他异常 → 审计 + `([text(f"internal error: {type(e).__name__}")], True)`（不泄露栈）。
4. 成功 → 审计（ok=True）+ `(blocks, False)`。
5. 审计的 `result` 用摘要：每个文本块只留前 200 字符，图片块记为 `{"type": "image", "bytes": <b64 长度>}`。

### 接口：`file_tools.py` / `search_tools.py` / `info_tools.py`

| 工具 | 参数（PascalCase，默认值） | 行为 |
|---|---|---|
| `read_file` | `Path`, `StartLine?`, `EndLine?`, `ByteOffset?=0` | `guard.resolve_read(Path)` → `read.read_file(real, start, end, offset)` → 块列表 |
| `write_file` | `Path`, `Content`, `Overwrite=false`, `Append=false` | `resolve_write` → 认领检查 → `write.write_file` → 认领本会话 → 文本结果 |
| `edit_file` | `Path`, `Target`, `Replacement`, `ReplaceAll=false` | `resolve_write` → 认领检查 → `edit.edit_file` → 认领本会话 → 文本结果 |
| `list_dir` | `Path` | `resolve_read`；不是目录 → `ToolError("Path must be a directory")` → `search.list_dir` |
| `grep_search` | `Path`, `Query`, `CaseInsensitive=false`, `IsRegex=false` | `resolve_read`；空 `Query` → `ToolError`；正则编译失败 → `ToolError("Query is not a valid regular expression")`；结果空 → `[no matches]` |
| `find_by_name` | `Path`, `Pattern` | `resolve_read`；空 `Pattern` → `ToolError`；结果空 → `[no matches]` |
| `server_info` | （无） | `{"connect", "local_url": f"http://127.0.0.1:{listen_port}/mcp", "public_url", "workspace": [...]}` 的 JSON 文本 |

**认领检查（共用函数 `claim_or_raise(ctx, real, sid)`）：** 遍历 `ctx.sessions.all()`，存在 `other.id != sid and other.claims.conflict(real)` → `ToolError(t("tool.claimed", lang, path=real, session=other.id))`。

**Handler 注册：** `file_tools.handlers() -> dict[str, Handler]`、`search_tools.handlers()`、`info_tools.handlers()`，键为工具名。`HANDLERS = {**file_tools.handlers(), **search_tools.handlers(), **info_tools.handlers()}` 放在 `dispatcher.py` 末尾供 Task 20 使用（命令与 Code Mode 工具在 Task 19/22 合并）。

### 测试场景：`tests/test_tools_files.py`

fixture：`ctx`（`AppContext`，`guard` 根为 `tmp_path/"ws"`，敏感目录 `tmp_path/"cfg"`，`lang="en"`，`sessions=SessionStore(7200)`，`audit=AuditLog(200)`，`approvals=Approvals()`），`call(name, **args)` = `await Dispatcher(ctx, HANDLERS).call(name, args)`，返回 `(blocks, is_error)`。`bind_session("S1")` 包裹 helper `as_session(sid, name, **args)`。

- [ ] `read_file(Path=a.txt)` → `is_error=False`，块文本以 `1\thello` 开头；`read_file(Path=dir)` → 错误，文本含 `directory`
- [ ] `read_file(Path="/outside.txt")`、`read_file(Path="relative.txt")` → 错误，含 `outside`/`absolute`；`read_file(Path=<敏感目录>/k)` → 含 `protected`
- [ ] `read_file(Path=a.png)`（有效 PNG 头）→ 首块 `{"type":"image"}`，审计摘要不含 base64 本体（`"data"` 键不存在）
- [ ] `write_file(Path=ws/new/d/f.txt, Content="x")` 创建成功；会话 S1 再写不带 `Overwrite` → 错误
- [ ] 认领：S1 写 `ws/a/b.txt` 后，S2 写 `ws/a/b.txt` → 错误含 `S1`；S2 写 `ws/a` → 错误；S2 写 `ws/a/b.txt/child.txt` → 错误（PathGuard 放行但认领冲突，或路径非法错误，二选一均可接受，断言 `is_error`）；S2 写 `ws/other.txt` → 成功；S1 自己再写 → 成功
- [ ] `write_file(Path=ws/new/d/f.txt, Content="x", ArtifactMetadata={"id": "a1"})` 创建成功（`ArtifactMetadata` 是兼容字段，忽略）；同样传 `ArtifactMetadata=None` 也成功
- [ ] `edit_file`：建立 `aaa\nbbb\nccc\n`，`edit_file(Target="bbb", Replacement="X", ArtifactMetadata=None)` 成功；`Target="zzz"` → 错误含 `not found`；`edit_file` 后路径被认领
- [ ] `list_dir(Path=ws)` → 含 `src/`；`list_dir(Path=a.txt)` → 含 `directory`；`list_dir` 不列出 `ws/.ssh/k`（敏感子目录条目被跳过）
- [ ] `grep_search(Path=ws, Query="foo")` → 文本含 `:2:`；`Query="["`, `IsRegex=true` → 含 `regular expression`；`Query=""` → 错误
- [ ] `find_by_name(Path=ws, Pattern="*.py")` → 含 `a.py`；无命中 → `[no matches]`
- [ ] `server_info()` → JSON 可解析，含 `connect`、`local_url` 以 `/mcp` 结尾、`workspace` 为列表
- [ ] 调度器：未知工具 → 错误含 `Unknown tool`；handler 内 `raise RuntimeError` → `internal error: RuntimeError`，审计 `recent()[0]["ok"] is False`；每次成功调用后审计 `recent()` 增 1 且 `session == "S1"`（在 `as_session("S1", ...)` 下）
- [ ] 参数：`read_file(Path=a.txt, StartLine="2")` 被接受（数字字符串）；`StartLine="x"` → 含 `must be an integer`

**实现要点：** handler 不自己 try/except，错误统一抛给调度器；返回的块只允许 `text` 与 `image` 两种。

**验收：** `uv run pytest tests/test_tools_files.py tests/test_runtime.py -q` 全绿。提交 `feat: dispatcher and file/search/info tools`。
