# gemini-win-bridge 实施计划 · 第 2b 部分 · Task 19：run_command 与 manage_task

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现命令执行工具：危险命令拦截 → 审批 → 执行 → 等待/后台化 → 任务管理（list/status/send_input/kill）。

**Spec:** 设计文档 §5.3、§5.6 审批流程、§2 用户决定（stdio 下危险命令永不可用；local serve 模式也走 `/web` 审批）；任务书 §2.4、§2.6.3。

**Files:** Create `src/gwb/tools/command_tools.py`, `tests/test_tools_commands.py`; Modify `src/gwb/commands/terminate.py`（增补 `has_console()`）

**先决修改：** `terminate.py` 增补 `has_console() -> bool`（Windows：`ctypes.windll.kernel32.GetConsoleWindow() != 0`，异常时 `False`；其他平台 `sys.stderr.isatty()`）。

### 接口：`command_tools.py`

- `handlers() -> dict[str, Handler]`，键 `run_command`、`manage_task`
- `_authorize(ctx, command, confirm, sid) -> str | None`：返回拒绝文本（`None` 表示放行）
- `_cwd(ctx) -> str`：第一个存在的工作区根；都不存在 → `ToolError("no workspace root exists")`
- `_task_json(task) -> str`：`json.dumps({"taskId","status","exitCode","output","truncated","daemon"}, ensure_ascii=False)`

**参数：**
- `run_command(CommandLine, toolSummary, WaitMsBeforeAsync=1000, IsDaemon=false, Confirm=false)`：`CommandLine`、`toolSummary` 必填非空字符串（`toolSummary` 截到 200 字符，只用于审计与任务列表）；`WaitMsBeforeAsync` 夹到 `WAIT_MS_MIN..WAIT_MS_MAX`
- `manage_task(Action, TaskId?, Input?)`：`Action ∈ {list, status, send_input, kill}`（其他 → `ToolError`）

**`_authorize` 的完整逻辑（照此实现）：**

```python
def _authorize(ctx, command: str, confirm: bool, sid: str) -> str | None:
    verdict = check_command(command, ctx.config.shell)
    if verdict.allowed:
        return None
    if not ctx.dangerous_ok:
        return t("tool.no_approval", ctx.lang)
    if confirm:
        approval = ctx.approvals.consume(command)
        if approval is None:
            return "No valid approval for this exact command. Run it again without Confirm to request a new approval."
        return None
    approval = ctx.approvals.create(sid, command, f"{verdict.category}: {verdict.reason}")
    return t("tool.dangerous", ctx.lang, reason=verdict.reason, url=ctx.web_base, id=approval.id)
```

文案：`tool.no_approval` 无占位符（Task 3 已定），内容为「Dangerous commands are not available in stdio mode. Start the server with 'gwb serve' and approve the command at its /web page.」；`tool.dangerous{reason,url,id}` 必须写明「同一命令 + `Confirm=true` 重试」。

**`run_command` 流程：**
1. 读参数；`sid = ctx.session().id`；`denied = _authorize(...)`，非空 → 审计已由调度器记录，返回 `text(denied)` 且**以错误返回**（抛 `ToolError(denied)`，使 `isError=true`，模型会重试）。
2. `shell = ctx.config.shell`；`resolve_shell(shell)` 为 `None` → `ToolError(f"shell {shell} is not installed")`。
3. `task = await runner.start(ctx.session().tasks, sid, command, shell, is_daemon, _cwd(ctx), summary)`。
4. `IsDaemon=true` → 立即返回 `_task_json(task)`（`status="running"`）。
5. 否则 `done = await runner.wait(task, wait_ms)`；返回 `_task_json(task)`（已完成时含完整输出，未完成时含当前输出 + 提示字段 `"hint": "still running; call manage_task with Action=status"`）。`_task_json` 在未完成时附 `hint`。

**`manage_task` 流程：**
- `list`：当前会话任务表全部（运行中在前，按 `started` 倒序）→ `json.dumps([{"taskId","status","daemon","summary","command"(截 200)}])`
- `status`：`TaskId` 必填；任务不属于当前会话或不存在 → `ToolError("unknown taskId")`；未结束则 `await runner.wait(task, ctx.config.hold_ms)`；返回 `_task_json(task)`
- `send_input`：任务必须运行中（否则 `ToolError("task is not running")`）；`Input` 必填；`runner.send_input(task, input)`；返回 `{"ok": true}`
- `kill`：任务必须运行中；`task.killed = True`；`await terminate_tree(task.proc, can_signal=not task.daemon and has_console())`；返回 `_task_json(task)`（`status="killed"`）

### 测试场景：`tests/test_tools_commands.py`

fixture `ctx` 同 Task 18，`dangerous_ok=True`，`shell="git-bash"`（找不到 Git Bash 则整文件 skip）。

- [ ] 放行：`run_command(CommandLine="echo ok", toolSummary="echo")` → `is_error=False`，JSON `status=="done"`，`output` 含 `ok`，审计 `recent()[0]["tool"] == "run_command"`
- [ ] 等待时序：`CommandLine="sleep 2", WaitMsBeforeAsync=500` → `status=="running"` 且有 `hint`；随后 `manage_task(Action="status", TaskId=id)` 在 ≤ 3 秒内返回 `status=="done"`
- [ ] 夹取：`WaitMsBeforeAsync=10` 实际按 500 执行（用 `sleep 0.3` 验证返回 `running`）；`WaitMsBeforeAsync=99999` 不报错
- [ ] `IsDaemon=true, CommandLine="sleep 30"` → 立即返回 `running`；`manage_task list` 含该任务且 `daemon==true`；`manage_task kill` → `status=="killed"`，且 `is_pid_alive(task.proc.pid)` 为假
- [ ] stdin：`CommandLine="read v; echo got:$v", WaitMsBeforeAsync=500` → `running`；`send_input(Input="hi")`；`status` 输出含 `got:hi`
- [ ] 危险拒绝：`run_command(CommandLine="rm -rf build", toolSummary="clean")` → `is_error=True`，文本含 `/web`；`ctx.approvals.pending()` 恰 1 条且 `command == "rm -rf build"`
- [ ] 未批准不可绕过：紧接上条 `run_command(..., Confirm=true)` → 错误含 `No valid approval`；进程数为 0（`manage_task list` 为空）
- [ ] 批准后重试：`ctx.approvals.approve(pending[0].id)`；`Confirm=true` 重试 → `status=="done"`，`output` 含 `build`；再次 `Confirm=true` → 错误（一次性消费，且会新建审批——断言 `pending()` 为 1）
- [ ] `toolSummary` 缺失 → 错误含 `toolSummary`
- [ ] stdio 模式：`ctx.dangerous_ok=False` 时 `rm -rf build` → 错误含 `stdio`，`pending()` 为空
- [ ] `manage_task(Action="bogus")` → 错误含 `Action`；`status` 不存在的 TaskId → 含 `unknown taskId`；另一会话 `S2` 查询 S1 的 TaskId → `unknown taskId`

**实现要点：** 危险命令的拒绝必须以 `isError=true` 返回（抛 `ToolError`），不要作为正常结果；`Confirm=true` 只在存在已批准且命令字符串完全相同时生效。

**验收：** `uv run pytest tests/test_tools_commands.py -q` 全绿。提交 `feat: run_command and manage_task with approval flow`。
