# gemini-win-bridge 实施计划 · 第 2b 部分 · Task 21：Code Mode 的 AST 校验器与协议

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现 Code Mode 的两层防护之一（静态层）：AST 校验器（名字规则 + 属性规则 + 裁剪 builtins）以及子进程与主服务之间的 JSON 行协议编解码。

**Spec:** 设计文档 §5.1、§5.2；任务书 §2.5。

**Files:** Create `src/gwb/codemode/__init__.py`（空）, `src/gwb/codemode/sandbox.py`, `src/gwb/codemode/protocol.py`, `tests/test_sandbox.py`

**设计补充 D4（须用户确认）：** 设计文档 §5.2 的 builtins 白名单没有包含任何异常类名，而 §5.2 又允许 `try`——没有 `ValueError` 就写不出 `except ValueError:`。本任务在白名单之外额外放行「内建异常类名」：从 `builtins` 模块取所有 `issubclass(x, BaseException)` 的类名（`Exception`、`ValueError`、`KeyError`、`TypeError`、`IndexError`、`StopIteration`、`StopAsyncIteration`、`ZeroDivisionError`、`RuntimeError`、`OSError` 等），worker 把它们一并注入 `__builtins__`。这只影响「能不能写 `except`」，不扩大任何访问能力。

### 完整代码：`src/gwb/codemode/sandbox.py`

```python
import ast
import builtins as _builtins
from collections.abc import Iterable

WHITELIST = frozenset("""abs all any ascii bin bool bytes callable chr dict divmod enumerate filter float
format frozenset hex int isinstance issubclass iter len list map max min next oct ord pow range repr
reversed round set slice sorted str sum tuple type zip""".split())
INJECTED = ("tools", "json", "print")
JSON_ATTRS = {"loads", "dumps"}
_METHOD_TYPES = (str, list, dict, set, tuple, int, float, bytes)
_REJECTED = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
              ast.With, ast.AsyncWith, ast.AsyncFor, ast.Global, ast.Nonlocal, ast.Yield, ast.YieldFrom)

EXCEPTION_NAMES = frozenset(n for n in dir(_builtins)
                             if isinstance(getattr(_builtins, n), type)
                             and issubclass(getattr(_builtins, n), BaseException))
SAFE_BUILTINS = {name: getattr(_builtins, name) for name in WHITELIST}
PUBLIC_METHODS = frozenset(n for t in _METHOD_TYPES for n in dir(t) if not n.startswith("_"))


class SnippetRejected(Exception):
    pass


def parse_snippet(code: str) -> ast.Module:
    """Wrap the snippet in an async def and restore the original line and column numbers."""
    indented = "".join(("    " + line) if line.strip() else line for line in code.splitlines(keepends=True))
    tree = ast.parse("async def __snippet__():\n" + indented)
    fn = tree.body[0]
    for node in ast.walk(tree):
        if node is fn:
            continue
        for attr in ("lineno", "end_lineno"):
            if getattr(node, attr, None) is not None:
                setattr(node, attr, getattr(node, attr) - 1)
        for attr in ("col_offset", "end_col_offset"):
            if getattr(node, attr, None) is not None:
                setattr(node, attr, getattr(node, attr) - 4)
    return ast.fix_missing_locations(tree)


class Validator:
    def __init__(self, tool_names: Iterable[str]):
        self.tools = frozenset(tool_names)
        self.assigned: set[str] = set()

    def validate(self, tree: ast.Module) -> None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                self.assigned.add(node.id)
            if isinstance(node, ast.ExceptHandler) and node.name:
                self.assigned.add(node.name)
        for stmt in tree.body[0].body:
            for node in ast.walk(stmt):
                self._check(node)

    def _check(self, node) -> None:
        if isinstance(node, _REJECTED):
            raise SnippetRejected(f"{type(node).__name__} is not allowed")
        if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, (ast.Store, ast.Del)):
            raise SnippetRejected("assignment to attributes or subscripts is not allowed")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)                 and node.func.attr in ("format", "format_map"):
            raise SnippetRejected("str.format/format_map are not available; use f-strings")
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in INJECTED:
            raise SnippetRejected(f"name {node.id!r} is reserved")
        if isinstance(node, ast.Attribute):
            self._attr(node)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id.startswith("_") or not (node.id in self.assigned or node.id in INJECTED
                                               or node.id in SAFE_BUILTINS or node.id in EXCEPTION_NAMES):
                raise SnippetRejected(f"name {node.id!r} is not available")
        elif isinstance(node, ast.Await):
            if not (isinstance(node.value, ast.Call) and self._is_tool(node.value.func)):
                raise SnippetRejected("await is only allowed on tools.<name>(...) calls")

    def _is_tool(self, func) -> bool:
        return (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                and func.value.id == "tools" and func.attr in self.tools)

    def _attr(self, node: ast.Attribute) -> None:
        if node.attr.startswith("_"):
            raise SnippetRejected("private names are not available")
        if node.attr in ("format", "format_map"):
            raise SnippetRejected("str.format/format_map are not available; use f-strings")
        if isinstance(node.value, ast.Name):
            if node.value.id == "json" and node.attr in JSON_ATTRS:
                return
            if node.value.id == "tools" and node.attr in self.tools:
                return
        if node.attr not in PUBLIC_METHODS:
            raise SnippetRejected(f"attribute {node.attr!r} is not available")
```

### 完整代码：`src/gwb/codemode/protocol.py`

```python
import json


def dump(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


def load(line: str | bytes) -> dict:
    return json.loads(line)
```

**消息格式（Task 22 使用）：**
- 主 → 子（启动头）：`{"code": str, "tools": [工具名...]}`
- 主 → 子（调用响应）：`{"id": int, "ok": true, "value": <任意>}` 或 `{"id": int, "ok": false, "error": str}`
- 子 → 主：`{"op": "log", "line": int|null, "text": str}`；`{"op": "call", "id": int, "name": str, "args": object}`；`{"op": "result", "value": <任意>}`；`{"op": "error", "text": str}`

### 测试场景：`tests/test_sandbox.py`

辅助：`ok(code, tools=("read_file","write_file"))` 不抛异常；`bad(code, tools=...)` 抛 `SnippetRejected`。

- [ ] 白名单与设计文档一致：`set(SAFE_BUILTINS) == WHITELIST` 且 `len(WHITELIST) == 42`；`"open" not in SAFE_BUILTINS`，`"print" not in SAFE_BUILTINS`，`"eval" not in SAFE_BUILTINS`，`"Exception" not in SAFE_BUILTINS`
- [ ] `EXCEPTION_NAMES` 含 `Exception`、`ValueError`、`KeyError`、`StopAsyncIteration`；`"int" not in EXCEPTION_NAMES`
- [ ] 放行：`text = await tools.read_file({"Path": "C:/x"})\nprint(text)\nreturn text`；`items = [i * 2 for i in range(3)]`；`d = json.loads("[1,2]")\nreturn json.dumps(d)`；`"a".upper()`；`[1, 2].copy()`；`{}.get("k")`；`f"{len(items)} items"`；`isinstance({}, dict)`
- [ ] 放行控制流：`for i in range(3):\n    if i == 1:\n        continue\nwhile False:\n    break\ntry:\n    int("x")\nexcept (ValueError, KeyError) as e:\n    print(e)\nfinally:\n    pass\nraise RuntimeError("done")`
- [ ] 放行 `print(6*7)`；`parse_snippet("print(6*7)\nreturn 1")` 的 `body[0].body[0].lineno == 1`、`col_offset == 0`、`body[0].body[1].lineno == 2`；`parse_snippet("  x = 1")` 的首语句 `col_offset == 2`
- [ ] 拒绝导入与动态执行：`import os`、`from json import loads`、`open("x")`、`eval("1")`、`exec("1")`、`compile("1","f","eval")`、`__import__("os")`、`getattr(x, "y")`、`globals()`、`vars()`、`locals()`、`input()`、`help`、`exit()`、`breakpoint()`、`dir()`、`super`、`object`、`memoryview`
- [ ] 拒绝下划线：`x.__class__`、`x._private`、`json.__dict__`、`json.tool`、`tools.not_a_tool`、`tools.read_file`（不在 `tools` 元组时）、`type(1).mro()`（`mro` 是 `type` 的公开方法但不在 `PUBLIC_METHODS`，因为 `type` 不在 `_METHOD_TYPES`）
- [ ] 拒绝 await 其他对象：`await asyncio.sleep(1)`、`await foo()`、`await tools.read_file`（非调用）
- [ ] 拒绝格式串属性通道：`"{0.__class__}".format(x)`、`"{0}".format_map(x)`、`list(map("{0.__class__}".format, [x]))`、`sorted([x], key="{0.__class__}".format)`（静态层禁用 str.format 族含传值，用 f-string）；拒绝注入名重绑：`tools = json` 后 `return tools`
- [ ] 拒绝结构：`def f(): pass`、`lambda: 1`、`class X: pass`、`with open("x"): pass`、`x.y = 1`、`x[0] = 1`、`del x[0]`、`global x`、`yield 1`、`async with x: pass`、`async for i in x: pass`
- [ ] 名字规则：`return undefined_name` 拒绝；`x = 1\nreturn x` 放行；`_x = 1\nreturn _x` 拒绝（下划线开头）；`except ValueError as e:\n    pass\nreturn e` 放行（`e` 被赋值）
- [ ] 语法错误：`parse_snippet("def (")` 抛 `SyntaxError`；`parse_snippet("")` 抛 `IndentationError`（worker 转为错误结果）

**实现要点：** 名字规则只认「片段内先赋值的局部变量 + 预注入 + 白名单 + 异常类名」，不维护作用域；`Name` 的 Store 上下文一律视为赋值。

**验收：** `uv run pytest tests/test_sandbox.py -q` 全绿。提交 `feat: Code Mode AST validator and JSON-line protocol`。
