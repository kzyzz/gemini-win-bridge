# gemini-win-bridge 实施计划 · 第 2b 部分 · Task 22a：Code Mode 工作进程

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现子进程入口 `gwb.codemode.worker`：接收启动头，二次校验片段，在裁剪后的命名空间里执行，`tools.<name>()` 通过 stdout 的 JSON 行协议回调主服务；片段的一切输出走 stderr。

**Spec:** 设计文档 §5.1（通道纪律、极简环境）、§5.2；任务书 §2.5。

**Files:** Create `src/gwb/codemode/worker.py`, `tests/test_worker.py`

### 完整代码：`src/gwb/codemode/worker.py`

```python
import asyncio
import json
import os
import sys
import traceback

import builtins as _builtins

from gwb.codemode.protocol import dump, load
from gwb.codemode.sandbox import EXCEPTION_NAMES, SAFE_BUILTINS, SnippetRejected, Validator, parse_snippet
from gwb.constants import CODEMODE_LOG_CHARS, CODEMODE_MAX_CALLS


class _StderrStream:
    def __init__(self, err):
        self._err = err

    def write(self, s):
        self._err.write(s)
        return len(s)

    def flush(self):
        self._err.flush()

    def isatty(self):
        return False

    encoding = "utf-8"


def _send(obj: dict) -> None:
    os.write(1, dump(obj).encode("utf-8"))


def _print(*args, sep=" ", end="\n", file=None, flush=False) -> None:
    text = sep.join(str(a) for a in args) + end
    try:
        line = sys._getframe(1).f_lineno
    except ValueError:
        line = None
    sys.stdout.write(f"[line {line}] {text}")


def _jsonable(value):
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)[:CODEMODE_LOG_CHARS]


class ToolProxy:
    def __init__(self, names):
        self._names = frozenset(names)
        self._calls = 0
        self._next = 0
        self._futures = {}

    def __getattr__(self, name):
        if name.startswith("_") or name not in self._names:
            raise AttributeError(name)

        async def call(*args, **kwargs):
            if args:
                if len(args) != 1 or not isinstance(args[0], dict):
                    raise TypeError("pass a single dict, e.g. tools.read_file({'Path': '...'})")
                params = args[0]
            else:
                params = kwargs
            if self._calls >= CODEMODE_MAX_CALLS:
                raise RuntimeError(f"tool call limit ({CODEMODE_MAX_CALLS}) reached")
            self._calls += 1
            self._next += 1
            call_id = self._next
            _send({"op": "call", "id": call_id, "name": name, "args": params})
            fut = asyncio.get_running_loop().create_future()
            self._futures[call_id] = fut
            resp = await fut
            if not resp.get("ok"):
                raise RuntimeError(resp.get("error", "tool call failed"))
            return resp.get("value")

        return call


async def _reader(proxy: ToolProxy) -> None:
    loop = asyncio.get_running_loop()
    stream = sys.stdin.buffer
    while True:
        line = await loop.run_in_executor(None, stream.readline)
        if not line:
            break
        msg = load(line)
        fut = proxy._futures.pop(msg.get("id"), None)
        if fut is not None and not fut.done():
            fut.set_result(msg)
    for fut in proxy._futures.values():
        if not fut.done():
            fut.set_exception(RuntimeError("server closed the channel"))


async def main() -> int:
    err = sys.stderr
    sys.stdout = _StderrStream(err)
    sys.__stdout__ = sys.stdout
    try:
        header = load(sys.stdin.buffer.readline())
    except ValueError:
        return 2
    try:
        tree = parse_snippet(header["code"])
    except SyntaxError:
        _send({"op": "error", "text": "snippet has a syntax error"})
        return 0
    try:
        Validator(header["tools"]).validate(tree)
    except SnippetRejected:
        _send({"op": "error", "text": "snippet rejected by the safety check"})
        return 0
    proxy = ToolProxy(header["tools"])
    ns = {"tools": proxy, "json": json, "print": _print, "__builtins__": SAFE_BUILTINS,
          "__name__": "__snippet__"}
    ns.update({n: getattr(_builtins, n) for n in EXCEPTION_NAMES})
    exec(compile(tree, "<snippet>", "exec"), ns)
    reader = asyncio.create_task(_reader(proxy))
    try:
        value = await ns["__snippet__"]()
        _send({"op": "result", "value": _jsonable(value)})
    except asyncio.CancelledError:
        raise
    except BaseException as e:
        traceback.print_exc()
        _send({"op": "error", "text": f"{type(e).__name__}: {e}"[:CODEMODE_LOG_CHARS]})
    finally:
        reader.cancel()
    return 0


def run() -> None:
    sys.exit(asyncio.run(main()))


if __name__ == "__main__":
    run()
```

### 测试场景：`tests/test_worker.py`

辅助 `run_worker(code, tools=("read_file", "write_file"), respond=None)`：用 `asyncio.create_subprocess_exec(sys.executable, "-m", "gwb.codemode.worker", stdin=PIPE, stdout=PIPE, stderr=PIPE, env={"PATH": os.environ["PATH"], "PYTHONIOENCODING": "utf-8", "SystemRoot": os.environ["SystemRoot"], "SystemDrive": os.environ.get("SystemDrive", "")})` 启动；写启动头 `dump({"code": code, "tools": list(tools)})`；逐行读 stdout：遇到 `{"op":"call"}` 时调用 `respond(name, args)` 取得 `(ok, value_or_error)` 并写回；收集直到 `result`/`error`；`communicate()` 收尾；返回 `(last_msg, stderr_text, stdout_lines)`。`respond` 默认对任何工具返回 `(True, "hello")`。

- [ ] `t = await tools.read_file({"Path": "x"})\nprint(t)\nreturn t.upper()` → `last["op"] == "result"`，`value == "HELLO"`；stdout 恰 2 行（call、result），call 的 `args == {"Path": "x"}`、`id == 1`；stderr 含 `[line 2] hello`
- [ ] `print(6*7)` → stderr 含 `[line 1] 42`；`last["op"] == "result"`，`value is None`
- [ ] 顺序多调用：`a = await tools.read_file({"Path": "a"})
b = await tools.write_file({"Path": "b"})
return a + b` → 两行 call（id 1、2），`value == "hellohello"`（沙箱不放行 asyncio，故不支持 gather 并发；已知限制见 Task 30）
- [ ] kwargs 形式：`await tools.read_file(Path="x")` → call 的 `args == {"Path": "x"}`
- [ ] 错误传递：`respond` 返回 `(False, "outside workspace")`；`try:\n    await tools.read_file({})\nexcept RuntimeError as e:\n    print(str(e))\nreturn "handled"` → stderr 含 `outside workspace`，`value == "handled"`
- [ ] 通道纪律：`print("x" * 3000)\n1 / 0` → stdout 仅 1 行且为 `error`，`text` 含 `ZeroDivisionError`；stderr 含 `Traceback`（协议未被 print/traceback 污染）
- [ ] 调用上限：`for i in range(65):\n    await tools.read_file({})\nreturn "ok"` → `error` 且 `text` 含 `tool call limit (64)`；stdout 恰 65 行（64 个 call + 1 个 error）
- [ ] 二次校验：`import os` → 仅 1 行 `error` 含 `safety check`；`def f(): pass` 同样被拒
- [ ] 语法错误：`def (` → `error` 含 `syntax error`
- [ ] 命名空间：`return print` → `result`（`print` 在命名空间中，不可序列化时回退为 repr）；`return sys` → 被 `safety check` 拒绝；`return json.dumps([1])` → `value == "[1]"`
- [ ] 环境隔离：手动启动 worker 时传 `env={"PATH": "", "PYTHONIOENCODING": "utf-8", "SystemRoot": os.environ["SystemRoot"], "SystemDrive": os.environ.get("SystemDrive", "")}`，`print("ok")` 仍正常 → 证明 worker 除系统目录外不依赖其他环境变量
- [ ] 损坏的启动头：stdin 写 `not json\n` → 退出码 2

**实现要点：** `_send` 直接写 fd 1；除 `_send` 外，worker 中任何地方不得写 `sys.__stdout__` 以外的 stdout；`sys.stdout` 在 `main()` 第一行就被替换。`print` 的行号来自 `f_lineno`（`parse_snippet` 已把行号还原为片段原始行号）。

**验收：** `uv run pytest tests/test_worker.py -q` 全绿。提交 `feat: Code Mode worker with stdout protocol and stderr-only logging`。
