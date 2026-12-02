# gemini-win-bridge 实施计划 · 第 2b 部分 · Task 22b：执行管理器与 Code Mode 工具

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 主服务侧的 `ExecutionManager`（启动 worker、转发工具调用到同一 Dispatcher、预算与超时、取消、保留策略）以及 `execute` / `poll_execution` / `cancel_execution` 三个工具。

**Spec:** 设计文档 §5.0 Code Mode 行、§5.1（单一共享预算）；任务书 §2.5。

**Files:** Create `src/gwb/codemode/manager.py`, `src/gwb/tools/codemode_tools.py`, `tests/test_codemode.py`; Modify `src/gwb/server/app.py`（把占位的空字典换成 `codemode_tools.handlers()`）

### 完整代码：`src/gwb/codemode/manager.py`

```python
import asyncio
import os
import secrets
import sys
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from gwb.codemode.protocol import dump, load
from gwb.codemode.sandbox import SnippetRejected, Validator, parse_snippet
from gwb.commands import runner
from gwb.commands.terminate import terminate_tree
from gwb.constants import (CODEMODE_KEEP, CODEMODE_LOG_CHARS, CODEMODE_LOG_MAX, CODEMODE_MAX_CONCURRENT,
                           CODEMODE_OUTPUT_BYTES, CODEMODE_TIMEOUT_S)
from gwb.tools.dispatcher import ToolError


@dataclass
class Execution:
    id: str
    session_id: str
    code: str
    status: str = "running"  # running | done | error | cancelled
    logs: deque = field(default_factory=lambda: deque(maxlen=CODEMODE_LOG_MAX))
    result: Any = None
    error: str | None = None
    calls: int = 0
    chars: int = 0
    started: float = field(default_factory=time.time)
    finished: float | None = None
    proc: Any = None
    tasks: list = field(default_factory=list)
    done: asyncio.Event = field(default_factory=asyncio.Event)


def _compact(blocks: list[dict]):
    if len(blocks) == 1 and blocks[0].get("type") == "text":
        return blocks[0]["text"]
    return [{"type": b["type"], "mimeType": b["mimeType"], "bytes": len(b["data"])} if b["type"] == "image" else b
            for b in blocks]


class ExecutionManager:
    def __init__(self, dispatcher, output_bytes: int = CODEMODE_OUTPUT_BYTES, timeout_s: float = CODEMODE_TIMEOUT_S):
        self.dispatcher = dispatcher
        self.output_bytes = output_bytes
        self.timeout_s = timeout_s
        self._items: dict[str, Execution] = {}

    def get(self, execution_id: str) -> Execution | None:
        return self._items.get(execution_id)

    def all(self) -> list[Execution]:
        return list(self._items.values())

    def running_count(self) -> int:
        return sum(1 for e in self._items.values() if e.status == "running")

    async def start(self, session_id: str, code: str) -> Execution:
        try:
            tree = parse_snippet(code)
        except SyntaxError:
            raise ToolError("code has a syntax error")
        try:
            Validator(self.dispatcher.tool_names()).validate(tree)
        except SnippetRejected as e:
            raise ToolError(f"code rejected: {e}")
        if self.running_count() >= CODEMODE_MAX_CONCURRENT:
            raise ToolError(f"execution limit ({CODEMODE_MAX_CONCURRENT}) reached; poll or cancel running executions")
        ex = Execution("e-" + secrets.token_hex(3), session_id, code)
        self._items[ex.id] = ex
        frozen = bool(getattr(sys, "frozen", False))
        argv = [sys.executable, "--code-mode-worker"] if frozen else [sys.executable, "-m", "gwb.codemode.worker"]
        ex.proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=tempfile.gettempdir(), creationflags=runner.creationflags(False),
            env={"PATH": os.environ.get("PATH", ""), "PYTHONIOENCODING": "utf-8"})
        ex.proc.stdin.write(dump({"code": code, "tools": self.dispatcher.tool_names()}).encode("utf-8"))
        await ex.proc.stdin.drain()
        ex.tasks = [asyncio.create_task(self._stdout(ex)), asyncio.create_task(self._stderr(ex)),
                    asyncio.create_task(self._timeout(ex))]
        return ex

    async def wait(self, ex: Execution, ms: float) -> Execution:
        try:
            await asyncio.wait_for(asyncio.shield(ex.done.wait()), ms / 1000)
        except asyncio.TimeoutError:
            pass
        return ex

    async def cancel(self, ex: Execution, reason: str = "cancelled by caller") -> None:
        await self._finish(ex, "cancelled", reason)

    def snapshot(self, ex: Execution, log_lines: int = 20) -> dict:
        return {"execution_id": ex.id, "status": ex.status, "result": ex.result, "error": ex.error,
                "tool_calls": ex.calls, "logs": list(ex.logs)[-log_lines:]}

    async def _finish(self, ex: Execution, status: str, error: str | None = None, result: Any = None) -> None:
        if ex.status != "running":
            return
        ex.status, ex.error, ex.result, ex.finished = status, error, result, time.time()
        await terminate_tree(ex.proc, can_signal=False)
        for t in ex.tasks:
            t.cancel()
        ex.done.set()
        finished = sorted((e for e in self._items.values() if e.status != "running"), key=lambda e: e.finished)
        for e in finished[:-CODEMODE_KEEP] if len(finished) > CODEMODE_KEEP else []:
            del self._items[e.id]

    async def _over_budget(self, ex: Execution, nbytes: int) -> bool:
        ex.chars += nbytes
        if ex.chars > self.output_bytes:
            await self._finish(ex, "cancelled", "output exceeds the 10 MB budget for this execution")
            return True
        return False

    async def _stdout(self, ex: Execution) -> None:
        while ex.status == "running":
            line = await ex.proc.stdout.readline()
            if not line:
                break
            try:
                msg = load(line)
            except ValueError:
                ex.logs.append("[protocol] unreadable line from worker")
                continue
            op = msg.get("op")
            if op == "call":
                ex.calls += 1
                ex.tasks.append(asyncio.create_task(self._handle(ex, msg)))
            elif op == "result":
                if not await self._over_budget(ex, len(dump(msg).encode("utf-8"))):
                    await self._finish(ex, "done", None, msg.get("value"))
            elif op == "error":
                await self._finish(ex, "error", str(msg.get("text", ""))[:CODEMODE_LOG_CHARS])
        if ex.status == "running":
            await self._finish(ex, "error", "worker exited without a result")

    async def _handle(self, ex: Execution, msg: dict) -> None:
        try:
            blocks, is_error = await self.dispatcher.call(msg["name"], msg.get("args") or {}, session_id=ex.session_id)
        except Exception as e:  # the snippet must always get an answer
            blocks, is_error = [{"type": "text", "text": f"internal error: {type(e).__name__}"}], True
        if is_error:
            resp = {"id": msg["id"], "ok": False,
                    "error": "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")}
        else:
            resp = {"id": msg["id"], "ok": True, "value": _compact(blocks)}
        try:
            ex.proc.stdin.write(dump(resp).encode("utf-8"))
            await ex.proc.stdin.drain()
        except (OSError, RuntimeError):
            pass

    async def _stderr(self, ex: Execution) -> None:
        while True:
            line = await ex.proc.stderr.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").rstrip("\r\n")[:CODEMODE_LOG_CHARS]
            if await self._over_budget(ex, len(text.encode("utf-8"))):
                return
            ex.logs.append(text)

    async def _timeout(self, ex: Execution) -> None:
        await asyncio.sleep(self.timeout_s)
        await self._finish(ex, "cancelled", f"execution exceeded {int(self.timeout_s)} seconds")
```

### 接口：`src/gwb/tools/codemode_tools.py`

- `handlers() -> dict[str, Handler]`：`execute`、`poll_execution`、`cancel_execution`
- `_yield(args) -> float`：`opt_int(args, "yield_time_ms", 默认)`，夹到 `500..10000`；`execute` 默认 5000，`poll_execution` 默认 10000
- `execute(code, yield_time_ms?)`：`ex = await ctx.executions.start(sid, req(args, "code"))` → `await wait(ex, _yield)` → `json.dumps(snapshot)` 文本块；`ctx.executions is None` → `ToolError("Code Mode is not available in this mode")`
- `poll_execution(execution_id, yield_time_ms?)`：`get` 为 `None` → `ToolError("unknown execution_id")`；等待后返回快照
- `cancel_execution(execution_id)`：`cancel` 后返回快照

### 测试场景：`tests/test_codemode.py`

fixture：`FakeDispatcher`（`tool_names() == ["read_file", "write_file", "slow"]`；`call()` 对 `read_file` 返回 `([text("hello")], False)`，对 `write_file` 返回 `([{"type":"image","data":"AAAA","mimeType":"image/png"}], False)`，对 `slow` 等待 `release` 事件后返回文本；记录 `(name, args, session_id)` 到 `calls`）；`mgr = ExecutionManager(fake)`。teardown：`release.set()`，取消所有运行中执行并等待。

- [ ] 完成：`start("sess-code", "t = await tools.read_file({\"Path\": \"x\"})\nprint(t)\nreturn t.upper()")` → `wait(5000)` 后 `status == "done"`、`result == "HELLO"`、`calls[0] == ("read_file", {"Path": "x"}, "sess-code")`、`logs` 中有以 `[line 2] hello` 开头的行
- [ ] 图片压缩：`return await tools.write_file({"Path": "x"})` → `result == [{"type": "image", "mimeType": "image/png", "bytes": 4}]`
- [ ] 调用上限：65 次 `read_file` → `status == "error"`，`error` 含 `tool call limit (64)`，`calls` 长度 64
- [ ] 取消：`start(..., "await tools.slow({})")` → `await asyncio.sleep(0.5)`；`cancel(ex)` → `status == "cancelled"`，2 秒内 `ex.proc.poll() is not None`
- [ ] 通道纪律：`print("x" * 3000)\n1 / 0` → `status == "error"`，`error` 含 `ZeroDivisionError`，`logs` 含 `Traceback`，`len(logs[-1]) <= 2000`
- [ ] 静态拒绝不启动进程：`start("s", "import os")` 抛 `ToolError` 含 `rejected`，`mgr.all() == []`；`start("s", "def (")` 抛含 `syntax error`
- [ ] 并发上限：启动 6 个 `slow`，第 7 个抛 `ToolError` 含 `execution limit (6)`
- [ ] 预算：`ExecutionManager(fake, output_bytes=20000)` + `while True:\n    print("x" * 2000)` → `status == "cancelled"`，`error` 含 `budget`
- [ ] 超时：`ExecutionManager(fake, timeout_s=1)` + `await tools.slow({})` → `status == "cancelled"`，`error` 含 `exceeded 1 seconds`
- [ ] 保留策略：顺序完成 33 个 `print(1)` → `len(mgr.all()) == 32`，最早的不在
- [ ] 极简环境：monkeypatch `asyncio.create_subprocess_exec` 包一层记录 `kwargs`，断言 `env == {"PATH": <当前 PATH>, "PYTHONIOENCODING": "utf-8"}`，其余参数走原函数
- [ ] 工具层：`ctx.executions = mgr`；`execute(code="print(1)\nreturn 2")` → `is_error=False`，JSON `status == "done"`、`result == 2`；`poll_execution(execution_id="nope")` → 含 `unknown execution_id`；`cancel_execution` 对已完成的执行返回 `status == "done"`（不报错）
- [ ] `ctx.executions = None` 时 `execute` → 含 `not available`

**实现要点：** 工具回调以发起执行的会话身份执行（`dispatcher.call(..., session_id=...)`），所以审计里会看到该会话的每一次 `read_file`；`_finish` 幂等；`_stdout` 在自身被取消前完成状态设置。

**验收：** `uv run pytest tests/test_codemode.py tests/test_app.py -q` 全绿；`uv run pytest -q` 全绿。提交 `feat: Code Mode execution manager and tools`。

---

**第 2 部分完成标准：** Task 13–22 各一次提交；`uv run pytest -q` 全绿；`git grep -n "subprocess" -- src/gwb/security` 无命中；`git grep -n "signal" -- src/gwb` 仅命中 `signals.py`。
