# gemini-win-bridge 实施计划 · 第 2a 部分 · Task 16：PowerShell 与 cmd 解析器

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 PowerShell 与 cmd 各写一个词法器和一个解析器，产出与 POSIX 相同的 `Cmd`，复用 `wrappers.expand` 剥离包装器与透传。

**Spec:** 设计文档 §5.6（PowerShell 别名、参数缩写、cmd 补充规则、内层命令再解析）；任务书 W-14。

**Files:** Create `src/gwb/security/parser_powershell.py`, `src/gwb/security/parser_cmd.py`, `tests/test_parser_ps_cmd.py`

**口径：** PowerShell 中 `$x = 右侧` 视为赋值，右侧若是命令调用则继续按命令分析；cmd 的 `if`/`for` 块无法可靠拆解，整条记为 `suspicious`（需审批）；`rem` 与 `::` 开头的行丢弃。

### 完整代码：`src/gwb/security/parser_powershell.py`

```python
import re

from gwb.security.lexer_posix import LexError, Tok, _match_paren
from gwb.security.wrappers import Cmd, expand

_VAR = re.compile(r"\$(env:)?[A-Za-z_]\w*")
_OPS2 = ("||", "&&", ">>")
_OPS1 = "|&;(){}>\n="


def lex(s: str) -> list[Tok]:
    toks: list[Tok] = []
    buf: list[str] = []
    quoted = False
    has_var = False

    def flush() -> None:
        nonlocal quoted, has_var
        if buf or quoted:
            toks.append(Tok("word", "".join(buf), has_var, quoted))
        buf.clear()
        quoted = False
        has_var = False

    def var(i: int) -> int:
        nonlocal has_var
        m = _VAR.match(s, i)
        if m is None:
            raise LexError("unrecognized variable syntax")
        buf.append(m.group(0))
        has_var = True
        return m.end()

    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c in " \t\r,":
            flush()
            i += 1
        elif s[i : i + 2] == "<#":
            j = s.find("#>", i + 2)
            i = n if j < 0 else j + 2
        elif c == "#" and not buf:
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif c == "`":
            i += 1
            if i < n and s[i] != "\n":
                buf.append(s[i])
                i += 1
        elif c == "'":
            j = i + 1
            out = []
            while j < n:
                if s[j] == "'":
                    if s[j + 1 : j + 2] == "'":
                        out.append("'")
                        j += 2
                    else:
                        break
                else:
                    out.append(s[j])
                    j += 1
            if j >= n:
                raise LexError("unterminated single-quoted string")
            buf.append("".join(out))
            quoted = True
            i = j + 1
        elif c == '"':
            i += 1
            while i < n and s[i] != '"':
                if s[i] == "`":
                    i += 1
                    if i < n and s[i] != "\n":
                        buf.append(s[i])
                        i += 1
                elif s[i : i + 2] == "$(":
                    flush()
                    k = _match_paren(s, i + 1)
                    if k < 0:
                        raise LexError("unterminated $(...)")
                    toks.append(Tok("subst", s[i + 2 : k]))
                    i = k + 1
                elif s[i] == "$":
                    i = var(i)
                else:
                    buf.append(s[i])
                    i += 1
            if i >= n:
                raise LexError("unterminated double-quoted string")
            quoted = True
            i += 1
        elif s[i : i + 2] == "$(":
            flush()
            k = _match_paren(s, i + 1)
            if k < 0:
                raise LexError("unterminated $(...)")
            toks.append(Tok("subst", s[i + 2 : k]))
            i = k + 1
        elif c == "$":
            i = var(i)
        elif s[i : i + 2] == "@(":
            flush()
            toks.append(Tok("op", "("))
            i += 2
        elif c in _OPS1:
            op = s[i : i + 2] if s[i : i + 2] in _OPS2 else c
            if op in (">", ">>") and "".join(buf).isdigit():
                buf.clear()
            flush()
            toks.append(Tok("op", op))
            i += len(op)
            if s[i : i + 1] == "&" and op in (">", ">>"):
                m = re.match(r"&-?\d*", s[i:])
                toks.append(Tok("word", m.group(0)))
                i += len(m.group(0))
        else:
            buf.append(c)
            i += 1
    flush()
    return toks


def parse(text: str, ctx) -> list[Cmd]:
    toks = lex(text)
    cmds: list[Cmd] = []
    words: list[Tok] = []
    assigns: dict[str, str] = {}

    def flush() -> None:
        nonlocal words, assigns
        if words or assigns:
            why = None
            if words:
                low = words[0].text.lower()
                if low == "." or low.startswith("["):
                    why = "dot-sources a script or builds code dynamically"
            cmds.append(Cmd("powershell", list(words), dict(assigns), [], why))
        words = []
        assigns = {}

    for t in toks:
        if t.kind == "subst":
            flush()
            cmds.extend(ctx.parse("powershell", t.text))
        elif t.kind == "op":
            if t.text == "=" and len(words) == 1:
                if words[0].text.lower().startswith("$env:"):
                    assigns[words[0].text[5:].upper()] = ""
                words = []
                continue
            flush()
        else:
            words.append(t)
    flush()
    return [e for c in cmds for e in expand(c, ctx)]
```

### 完整代码：`src/gwb/security/parser_cmd.py`

```python
import re

from gwb.security.lexer_posix import Tok
from gwb.security.wrappers import Cmd, expand

_OPS2 = ("&&", "||", ">>")
_OPS1 = "&|()<>\n"


def lex(s: str) -> list[Tok]:
    toks: list[Tok] = []
    buf: list[str] = []
    has_var = False
    quoted = False

    def flush() -> None:
        nonlocal has_var, quoted
        if buf or quoted or has_var:
            toks.append(Tok("word", "".join(buf), has_var, quoted))
        buf.clear()
        has_var = False
        quoted = False

    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c in " \t\r":
            flush()
            i += 1
        elif c == "^":
            i += 1
            if i < n:
                buf.append(s[i])
                i += 1
        elif c == '"':
            i += 1
            while i < n and s[i] != '"':
                if s[i] in "%!":
                    m = re.match(r"([%!])[^%!\n]+\1", s[i:])
                    if m:
                        has_var = True
                        i += m.end()
                        continue
                buf.append(s[i])
                i += 1
            i += 1
            quoted = True
        elif c == "%":
            m = re.match(r"%[^%\n]+%", s[i:])
            if m:
                has_var = True
                i += m.end()
            else:
                buf.append(c)
                i += 1
        elif c == "!":
            m = re.match(r"![^!\n]+!", s[i:])
            if m:
                has_var = True
                i += m.end()
            else:
                buf.append(c)
                i += 1
        elif c == "@" and not buf:
            i += 1
        elif c in _OPS1:
            op = s[i : i + 2] if s[i : i + 2] in _OPS2 else c
            flush()
            toks.append(Tok("op", op))
            i += len(op)
        else:
            buf.append(c)
            i += 1
    flush()
    return toks


def parse(text: str, ctx) -> list[Cmd]:
    toks = lex(text)
    cmds: list[Cmd] = []
    words: list[Tok] = []

    def flush() -> None:
        nonlocal words
        if words:
            cmds.append(Cmd("cmd", list(words), {}, []))
        words = []

    for t in toks:
        if t.kind == "op":
            flush()
        else:
            words.append(t)
    flush()
    out: list[Cmd] = []
    for c in cmds:
        head = c.argv[0].text.lower()
        if head == "rem" or head.startswith("::"):
            continue
        if head in ("if", "for"):
            c.suspicious = "if/for block cannot be inspected"
        out.extend(expand(c, ctx))
    return out
```

### 测试场景：`tests/test_parser_ps_cmd.py`

`Ctx` 替身同 Task 15；`PS(s)` / `C(s)` 返回 `[(argv 文本列表, assigns, suspicious)]`。

**PowerShell：**
- [ ] `PS("Get-ChildItem | Remove-Item -Recurse x; Write-Output ok")` == `[(["Get-ChildItem"],{}),(["Remove-Item","-Recurse","x"],{}),(["Write-Output","ok"],{})]`
- [ ] `PS("ri -r 'a b' -fo")` 得 `["ri","-r","a b","-fo"]`；`PS("rm `$HOME -r")` 得 `["rm","$HOME","-r"]`（反引号转义）
- [ ] `PS("$env:GIT_EDITOR = \"x\"; git commit")` == `[(["x"],{"GIT_EDITOR":""}),(["git","commit"],{})]`；`PS("$x = Remove-Item -Recurse y")` == `[(["Remove-Item","-Recurse","y"],{})]`（赋值左侧被丢弃，空 argv 的 Cmd 由守卫层忽略）
- [ ] `PS("Write-Output \"$(Remove-Item -Recurse x)\"")` → `calls == [("powershell","Remove-Item -Recurse x")]`，并产出 `["INNER:Remove-Item -Recurse x"]`
- [ ] `PS("if (Test-Path x) { rm -r y }")` 产出 `["if"]`、`["Test-Path","x"]`、`["rm","-r","y"]`
- [ ] `PS(". .\\evil.ps1")` 的第一条 `suspicious` 非空
- [ ] `PS("cmd /c \"del /s /q x\"")` → `calls == [("cmd","del /s /q x")]`
- [ ] `PS("Get-Content a.txt > out.log")` 得 `["Get-Content","a.txt"]`、`["out.log"]`（重定向目标成为独立命令，规则表对它返回 None）
- [ ] `PS("Write-Output 'unterminated")` 抛 `LexError`

**cmd：**
- [ ] `C("dir && del /s /q x & echo ok")` == `[["dir"],["del","/s","/q","x"],["echo","ok"]]`
- [ ] `C("echo ^& hi")` == `[["echo","&","hi"]]`；`C("echo \"a b\"")` == `[["echo","a b"]]`
- [ ] `C("echo %CD% !VAR!")` 的 argv 为 `["echo","",""]`，两个空词 `has_var=True`；`C("echo %CD%")` 得 `["echo",""]`；`C("\"%CD%\" x")` 得 `["","x"]` 且首词 `has_var=True`（引号内变量同样展开为空词）
- [ ] `C("set GIT_EDITOR=x & git commit")` == `[([],{"GIT_EDITOR":"x"}),(["git","commit"],{})]`
- [ ] `C("if exist x del /s /q y")` 的唯一一条 `suspicious` 非空
- [ ] `C("@echo off & rem comment & :: label & dir")` == `[["echo","off"],["dir"]]`
- [ ] `C("start \"\" /min powershell -Command \"rm -r x\"")` → `calls == [("powershell","rm -r x")]`
- [ ] `C("call cmd /c del /s x")` → `calls == [("cmd","del /s x")]`；`C("call build.bat")` 的 `suspicious` 为 `"runs a batch file"`
- [ ] `C("python -m pytest")` == `[["python","-m","pytest"]]`

**验收：** `uv run pytest tests/test_parser_ps_cmd.py tests/test_wrappers.py -q` 全绿。提交 `feat: PowerShell and cmd lexers and parsers`。
