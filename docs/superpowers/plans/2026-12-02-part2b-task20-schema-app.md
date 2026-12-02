# gemini-win-bridge 实施计划 · 第 2b 部分 · Task 20：schema 清洗与 MCP 应用组装

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 定义 12 个工具（11 个 + `server_info`）的 Gemini 兼容 schema，实现 schema 清洗，并用 MCP SDK 低层 `Server` 组装应用（HTTP 与 stdio 共用）。

**Spec:** 设计文档 §5.12、§4；任务书 §2.2（工具名与参数名以此为准）。

**Files:** Create `src/gwb/server/__init__.py`（空）, `src/gwb/server/schema.py`, `src/gwb/server/app.py`, `tests/test_schema.py`, `tests/test_app.py`

### 第 0 步：核对 SDK 签名（必做，写进提交信息）

```bash
uv run python -c "import inspect; from mcp.server import Server; print(inspect.signature(Server.__init__))"
uv run python -c "import mcp.types as t; print(t.CallToolResult.model_fields); print(t.Tool.model_fields); print(t.TextContent.model_fields)"
```

以实际输出为准：`Server` 的 `instructions` / `on_list_tools` / `on_call_tool` 形参名、`CallToolResult` 的错误字段名（`is_error` 或 `isError`）、`Tool` 的 `input_schema`/`inputSchema`。本计划按 snake_case 书写，字段名不同则照 SDK 改，测试断言同样跟随。

### 完整代码：`src/gwb/server/schema.py`

```python
_DROP = ("title", "format", "examples", "$schema", "additionalProperties")
_UNIONS = ("anyOf", "oneOf")


def _has_null(node) -> bool:
    return isinstance(node, dict) and any(b == {"type": "null"} for key in _UNIONS for b in node.get(key, []))


def sanitize(node, _defs=None):
    """Gemini-compatible schema: drop metadata keys, inline $ref/$defs, collapse null unions."""
    if isinstance(node, list):
        return [sanitize(x, _defs) for x in node]
    if not isinstance(node, dict):
        return node
    if isinstance(node.get("$defs"), dict):
        _defs = node["$defs"]
    props = node.get("properties")
    if isinstance(props, dict) and isinstance(node.get("required"), list):
        nullable = {k for k, v in props.items() if _has_null(v)}
        if nullable:
            node = {**node, "required": [r for r in node["required"] if r not in nullable]}
    out = {}
    for k, v in node.items():
        if k in _DROP or k.startswith("x-") or k == "$defs":
            continue
        if k in _UNIONS:
            branches = [sanitize(b, _defs) for b in v if b != {"type": "null"}]
            if len(branches) == 1:
                out.update(branches[0])
            elif branches:
                out[k] = branches
        elif k == "$ref" and isinstance(v, str) and "#/$defs/" in v and isinstance(_defs, dict):
            out.update(sanitize(_defs.get(v.split("/")[-1], {}), _defs))
        else:
            out[k] = sanitize(v, _defs)
    return out
```

### 工具定义：`src/gwb/server/app.py`

- `TOOLS: list[dict]`，每项 `{"name", "description", "input_schema"}`；`input_schema` 形如 `{"type": "object", "properties": {...}, "required": [...]}`；每个参数只写 `type` 与 `description`（不写 `title`/`format`）。
- `build_server(ctx) -> tuple[Server, Dispatcher]`
- `INSTRUCTIONS: dict[str, str]`（`en`/`zh`），按任务书 §2.2 末尾必含 5 项：(1) 工作区根路径（多根时全部列出，按实际配置填入）；(2) 工具使用指南：优先 `list_dir`/`grep_search`/`find_by_name` 探路，用 `run_command` 跑测试、构建与 git；(3) 非守护命令的等待规则（`WaitMsBeforeAsync` 范围，未结束转 `manage_task`）；(4) 认领规则：「一个 Gemini 会话写过的路径，其他会话不得写」；(5) 危险命令审批规则：拒绝后需 owner 批准，再以 `Confirm=true` 重试同一调用。另附一句：路径必须是绝对 Windows 路径、批量操作用 `execute`。

| 工具 | 参数与类型（`*` 为必填） | 描述要点 |
|---|---|---|
| `read_file` | `Path*` str, `StartLine` int, `EndLine` int, `ByteOffset` int | 带行号返回；超限提示续读；图片内联 |
| `write_file` | `Path*`, `Content*`, `Overwrite` bool, `Append` bool, `ArtifactMetadata` anyOf[object, null] | 两者互斥；已存在需 `Overwrite=true`；`ArtifactMetadata` 为兼容字段，忽略 |
| `edit_file` | `Path*`, `Target*`, `Replacement*`, `ReplaceAll` bool, `ArtifactMetadata` anyOf[object, null] | 精确替换，多匹配需上下文或 `ReplaceAll`；`ArtifactMetadata` 忽略 |
| `list_dir` | `Path*` | 目录名带 `/`，最多 500 条 |
| `grep_search` | `Path*`, `Query*`, `CaseInsensitive` bool, `IsRegex` bool | `文件:行号:内容`，最多 100 命中 |
| `find_by_name` | `Path*`, `Pattern*` | glob，含目录，最多 100 命中 |
| `run_command` | `CommandLine*`, `toolSummary*` str, `WaitMsBeforeAsync` int, `IsDaemon` bool, `Confirm` bool | `toolSummary` 为一句话用途说明；等待 500–10000 ms；危险命令需审批 |
| `manage_task` | `Action*` str enum `[list, status, send_input, kill]`, `TaskId` str, `Input` str | 任务跟进 |
| `execute` | `code*` str, `yield_time_ms` int | 异步 Python 片段，`await tools.<name>({...})`，`return` 返回结果 |
| `poll_execution` | `execution_id*`, `yield_time_ms` int | 等待运行中的执行 |
| `cancel_execution` | `execution_id*` | 取消执行 |
| `server_info` | （无参数） | 连接模式、本地/公网 MCP 地址、工作区 |

`build_server(ctx) -> tuple[Server, Dispatcher]` 组装：`Dispatcher(ctx, {**HANDLERS, **command_tools.handlers(), **codemode_tools.handlers()})`；`Server` 为 `mcp.server.lowlevel.server.Server`（SDK 2.3，不用高层 `MCPServer`：其 `add_tool` 会把 `args: dict` 包成 `{"args": {...}}`，与扁平参数不符）。`app.py` 暴露：

- `SERVER_NAME = "gemini-win-bridge"`、`version() -> str`（`importlib.metadata.version("gwb")`，失败回退常量）
- `tool_defs() -> list[Tool]`：`[Tool(name=t["name"], description=t["description"], input_schema=sanitize(t["input_schema"])) for t in TOOLS]`
- `async def list_tools() -> ListToolsResult`（`ListToolsResult(tools=tool_defs())`）
- `session_id_of(request) -> str | None`：`request.headers.get("mcp-session-id")`（`request` 为 None 时返回 None）
- `async def call_tool(dispatcher, name, args, session_id) -> CallToolResult`：调度后把块转成 `TextContent(type="text", text=...)` / `ImageContent(type="image", data=..., mimeType=...)`，返回 `CallToolResult(content=[...], is_error=err)`；未知工具名 → `is_error=True`、文案 `tool.unknown`
- `build_server(ctx) -> tuple[Server, Dispatcher]`：`Server(SERVER_NAME, version=version(), instructions=INSTRUCTIONS[ctx.language], on_list_tools=lambda ctx_, params: list_tools(), on_call_tool=lambda rc, params: call_tool(dispatcher, params.name, dict(params.arguments or {}), session_id_of(rc.request)))`

Task 22 之前 `codemode_tools` 不存在：本任务先用空字典占位并在 Task 22 替换（提交信息注明）。

### 测试场景：`tests/test_schema.py`

- [ ] `sanitize({"type":"string","title":"Path","format":"uri","examples":["a"],"x-foo":1})` == `{"type":"string"}`
- [ ] `sanitize({"anyOf":[{"type":"string"},{"type":"null"}],"required":["a"]})` 字段级用例：`{"type":"object","properties":{"a":{"anyOf":[{"type":"integer"},{"type":"null"}]}},"required":["a"]}` → `properties.a == {"type":"integer"}` 且 `required` 变为 `[]`
- [ ] `sanitize({"anyOf":[{"type":"string"},{"type":"integer"}]})` 原样保留 `anyOf`
- [ ] `sanitize({"$defs":{"M":{"type":"object"}},"properties":{"m":{"$ref":"#/$defs/M"}}})` → `properties.m == {"type":"object"}` 且无 `$defs`/`$ref`
- [ ] 12 个工具逐一断言：清洗后 `json.dumps` 不含 `"anyOf"`、`"oneOf"`、`"$ref"`、`"title"`、`"format"`、`"additionalProperties"`；`required` 与上表一致；`properties` 键与上表参数名逐一相等（含大小写：`toolSummary`、`yield_time_ms`、`execution_id` 为小写，其余 PascalCase）
- [ ] `write_file` 清洗后 `properties.ArtifactMetadata == {"type": "object"}`，`ArtifactMetadata` 不在 `required` 中；`edit_file` 同理

### 测试场景：`tests/test_app.py`

fixture：真实 `AppContext`（同 Task 18），`server, dispatcher = build_server(ctx)`；`tools = (await list_tools()).tools`；`res = await call_tool(dispatcher, "server_info", {}, None)`。

- [ ] `[t.name for t in tools]` 恰为 12 个，与上表名称集合相等
- [ ] `res.is_error` 为假，`res.content[0].text` 可 `json.loads` 且含 `connect`
- [ ] `call_tool(dispatcher, "nope", {}, None)` → `is_error` 为真，文本含 `Unknown tool`
- [ ] `call_tool(..., "read_file", {"Path": str(ws/"a.txt")}, None)` → 文本以 `1\t` 开头；`call_tool(..., "write_file", {"Path": "/outside.txt", "Content": "x"}, None)` → `is_error` 为真
- [ ] 传 `session_id="sess-http"` 调用后 `ctx.audit.recent()[-1]["session"] == "sess-http"`
- [ ] `server.server_info.instructions` 等于 `INSTRUCTIONS[ctx.language]`；`server.server_info.name == "gemini-win-bridge"`

**验收：** `uv run pytest tests/test_schema.py tests/test_app.py -q` 全绿。提交 `feat: Gemini-compatible schemas and MCP server assembly`。
