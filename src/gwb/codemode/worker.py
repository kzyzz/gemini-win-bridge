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
