# gemini-win-bridge 实施计划 · 第 2a 部分 · Task 13：POSIX 词法器

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 手写 POSIX（Git Bash）词法器，把一条命令拆成「词 / 操作符 / 命令替换」三种记号，解析引号、ANSI-C 引号、变量、重定向、heredoc。

**Spec:** 设计文档 §5.6；任务书 §2.6.3、W-14。

**Files:** Create `src/gwb/security/__init__.py`（空）, `src/gwb/security/lexer_posix.py`, `tests/test_lexer_posix.py`

**约定：** 本任务只做词法，不做判定。无法闭合的引号、`$()`、heredoc 一律抛 `LexError`（守卫层把 `LexError` 视为「需要审批」）。

### 完整代码：`src/gwb/security/lexer_posix.py`

```python
import os
import re
from dataclasses import dataclass

KNOWN_VARS = ("HOME", "PWD", "OLDPWD")
_NAME = re.compile(r"[A-Za-z_]\w*")
_OPS3 = ("&>>", "<<<", "<<-")
_OPS2 = (">>", "<<", "<>", ">|", "&>", "|&", "&&", "||", ";;", ";&")
_OPS1 = "|&;<>()\n"
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v",
            "\\": "\\", "'": "'", '"': '"', "e": "\x1b", "E": "\x1b"}


class LexError(Exception):
    pass


@dataclass
class Tok:
    kind: str  # "word" | "op" | "subst"
    text: str
    has_var: bool = False
    quoted: bool = False


def _match_paren(s: str, i: int) -> int:
    """s[i] == '('; return index of the matching ')' or -1."""
    depth = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
        elif c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                return -1
            i = j + 1
        elif c == '"':
            j = _match_dquote(s, i)
            if j < 0:
                return -1
            i = j
        elif c == "`":
            j = i + 1
            while j < n and s[j] != "`":
                j += 2 if s[j] == "\\" else 1
            if j >= n:
                return -1
            i = j + 1
        else:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
    return -1


def _match_dquote(s: str, i: int) -> int:
    """s[i] == '"'; return index just past the closing quote, or -1."""
    i += 1
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
        elif c == '"':
            return i + 1
        elif c == "`":
            j = i + 1
            while j < n and s[j] != "`":
                j += 2 if s[j] == "\\" else 1
            if j >= n:
                return -1
            i = j + 1
        elif c == "$" and s[i + 1 : i + 2] == "(":
            j = _match_paren(s, i + 1)
            if j < 0:
                return -1
            i = j + 1
        else:
            i += 1
    return -1


def _ansi_c(s: str, i: int) -> tuple[str, int]:
    """s[i:i+2] == "$'"; return (decoded, index past the closing quote)."""
    n = len(s)
    j = i + 2
    out = []
    while j < n and s[j] != "'":
        if s[j] != "\\" or j + 1 >= n:
            out.append(s[j])
            j += 1
            continue
        e = s[j + 1]
        if e in _ESCAPES:
            out.append(_ESCAPES[e])
            j += 2
        elif e in "xX":
            m = re.match(r"[0-9A-Fa-f]{1,2}", s[j + 2 :])
            if m:
                out.append(chr(int(m.group(0), 16)))
                j += 2 + len(m.group(0))
            else:
                out.append("x")
                j += 2
        elif e in "01234567":
            m = re.match(r"[0-7]{1,3}", s[j + 1 :])
            out.append(chr(int(m.group(0), 8)))
            j += 1 + len(m.group(0))
        elif e == "c" and j + 2 < n:
            out.append(chr(ord(s[j + 2]) & 0x1F))
            j += 3
        else:
            out.append(e)
            j += 2
    if j >= n:
        raise LexError("unterminated $'...' quoting")
    return "".join(out), j + 1


def _dollar(s: str, i: int, env: dict) -> tuple[str, bool, int]:
    """s[i] == '$'; return (text, unresolved, index after)."""
    c = s[i + 1 : i + 2]
    if c == "{":
        j = s.find("}", i + 2)
        if j < 0:
            raise LexError("unterminated ${...}")
        inner = s[i + 2 : j]
        if _NAME.fullmatch(inner) and inner in KNOWN_VARS:
            return env.get(inner, ""), False, j + 1
        return "", True, j + 1
    m = _NAME.match(s, i + 1)
    if m:
        return (env.get(m.group(0), ""), False, m.end()) if m.group(0) in KNOWN_VARS else ("", True, m.end())
    if c and c in "@*#?-$!0123456789":
        return "", True, i + 2
    return "$", False, i + 1


def _heredoc_delim(s: str, i: int) -> tuple[str, int]:
    n = len(s)
    while i < n and s[i] in " \t":
        i += 1
    if i >= n or s[i] in "\n;&|()<":
        raise LexError("missing here-document delimiter")
    if s[i] in "'\"":
        j = s.find(s[i], i + 1)
        if j < 0:
            raise LexError("unterminated here-document delimiter")
        return s[i + 1 : j], j + 1
    m = re.match(r"[^\s;&|()<>]+", s[i:])
    return m.group(0), i + len(m.group(0))


def _skip_heredocs(s: str, i: int, pending: list[tuple[str, bool]]) -> int:
    n = len(s)
    for delim, strip_tabs in pending:
        found = False
        while i < n:
            j = s.find("\n", i)
            end = n if j < 0 else j
            line = s[i:end]
            if (line.lstrip("\t") if strip_tabs else line) == delim:
                i = n if j < 0 else j + 1
                found = True
                break
            if j < 0:
                break
            i = j + 1
        if not found:
            raise LexError("unterminated here-document")
    return i


def lex(s: str, env: dict | None = None) -> list[Tok]:
    env = os.environ if env is None else env
    toks: list[Tok] = []
    buf: list[str] = []
    quoted = False
    has_var = False
    heredocs: list[tuple[str, bool]] = []

    def flush() -> None:
        nonlocal quoted, has_var
        if buf or quoted:
            toks.append(Tok("word", "".join(buf), has_var, quoted))
        buf.clear()
        quoted = False
        has_var = False

    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c in " \t\r":
            flush()
            i += 1
        elif c == "\\":
            if i + 1 < n:
                if s[i + 1] != "\n":
                    buf.append(s[i + 1])
                i += 2
            else:
                i += 1
        elif c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise LexError("unterminated single quote")
            buf.append(s[i + 1 : j])
            quoted = True
            i = j + 1
        elif s[i : i + 2] == "$'":
            text, i = _ansi_c(s, i)
            buf.append(text)
            quoted = True
        elif c == "#" and not buf:
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif c == '"':
            j = _match_dquote(s, i)
            if j < 0:
                raise LexError("unterminated double quote")
            i += 1
            while i < j - 1:
                ch = s[i]
                if ch == "\\":
                    nxt = s[i + 1]
                    if nxt in '$`"\\':
                        buf.append(nxt)
                    elif nxt != "\n":
                        buf.append("\\" + nxt)
                    i += 2
                elif ch == "$" and s[i + 1 : i + 2] == "(":
                    flush()
                    k = _match_paren(s, i + 1)
                    if k < 0:
                        raise LexError("unterminated $(...)")
                    toks.append(Tok("subst", s[i + 2 : k]))
                    i = k + 1
                elif ch == "`":
                    k = i + 1
                    while k < j - 1 and s[k] != "`":
                        k += 2 if s[k] == "\\" else 1
                    if k >= j - 1:
                        raise LexError("unterminated backtick")
                    flush()
                    toks.append(Tok("subst", s[i + 1 : k]))
                    i = k + 1
                elif ch == "$":
                    text, unresolved, i = _dollar(s, i, env)
                    buf.append(text)
                    has_var = has_var or unresolved
                else:
                    buf.append(ch)
                    i += 1
            quoted = True
            i = j
        elif c == "`":
            k = i + 1
            while k < n and s[k] != "`":
                k += 2 if s[k] == "\\" else 1
            if k >= n:
                raise LexError("unterminated backtick")
            flush()
            toks.append(Tok("subst", s[i + 1 : k]))
            i = k + 1
        elif c == "$" and s[i + 1 : i + 2] == "(":
            flush()
            k = _match_paren(s, i + 1)
            if k < 0:
                raise LexError("unterminated $(...)")
            toks.append(Tok("subst", s[i + 2 : k]))
            i = k + 1
        elif c == "<" and s[i + 1 : i + 2] == "(":
            flush()
            k = _match_paren(s, i + 1)
            if k < 0:
                raise LexError("unterminated <(...)")
            toks.append(Tok("subst", s[i + 2 : k]))
            i = k + 1
        elif c == "$":
            text, unresolved, i = _dollar(s, i, env)
            buf.append(text)
            has_var = has_var or unresolved
        elif c in _OPS1:
            if s[i : i + 3] in _OPS3:
                op = s[i : i + 3]
            elif s[i : i + 2] in _OPS2:
                op = s[i : i + 2]
            else:
                op = c
            if op in (">", ">>", "<", "<>", "&>") and "".join(buf).isdigit():
                buf.clear()
            flush()
            toks.append(Tok("op", op))
            i += len(op)
            if s[i : i + 1] == "&" and op in (">", ">>", "<", "<>"):
                m = re.match(r"&-?\d*", s[i:])
                toks.append(Tok("word", m.group(0)))
                i += len(m.group(0))
            if op in ("<<", "<<-"):
                delim, i = _heredoc_delim(s, i)
                toks.append(Tok("word", delim))
                heredocs.append((delim, op == "<<-"))
            if op == "\n" and heredocs:
                i = _skip_heredocs(s, i, heredocs)
                heredocs.clear()
        else:
            buf.append(c)
            i += 1
    flush()
    return toks
```

### 测试场景：`tests/test_lexer_posix.py`

辅助：`W(text, has_var=False, quoted=False)` / `O(text)` / `S(text)` 构造 `Tok`；`lex(s, env={})` 固定传空 env。

- [ ] `lex("rm -rf /")` == `[W("rm"), W("-rf"), W("/")]`
- [ ] `lex("echo 'a b' \"c d\"")` == `[W("echo"), W("a b", quoted=True), W("c d", quoted=True)]`
- [ ] `lex("a;b&&c|d||e&f")` 的 op 序列为 `[";","&&","|","||","&"]`，词为 `a b c d e f`
- [ ] `lex("r$'\\x6d' $'\\x2drf' /")` == `[W("rm", quoted=True), W("-rf", quoted=True), W("/")]`（`\x` 解码，`\055` 八进制同样得 `-`）
- [ ] `lex("rm $(echo -rf) x")` == `[W("rm"), S("echo -rf"), W("x")]`
- [ ] `lex("echo `cat f`")` 的第二项为 `S("cat f")`
- [ ] `lex("echo $HOME/x")`（env `HOME=C:\\Users\\u`）得 `W("C:\\Users\\u/x")`，`has_var=False`
- [ ] `lex("echo $SECRET")` 与 `lex("echo ${SECRET}")` 均得 `W("echo")` + `W("", has_var=True)`；`${PWD}` 展开、`${PWD:-x}` 记为未解析
- [ ] `lex("cat <<EOF\\nrm -rf x\\nEOF\\necho ok")` == `[W("cat"), O("<<"), W("EOF"), O("\\n"), W("echo"), W("ok")]`；`<<-EOF` 同理；`cat <<EOF\\nnever ends` 抛 `LexError`
- [ ] `lex("cmd 2>&1 > out >> log")` == `[W("cmd"), O(">"), W("&1"), O(">"), W("out"), O(">>"), W("log")]`
- [ ] `lex("echo a # rm -rf /")` == `[W("echo"), W("a")]`
- [ ] `lex("echo 'unterminated")`、`lex("echo $(rm")` 抛 `LexError`

**实现要点：** 注意 `2>&1` 中文件描述符 `2` 不单独成词；heredoc 正文在遇到换行操作符时整段跳过；反斜杠换行为续行不入词。

**验收：** `uv run pytest tests/test_lexer_posix.py -q` 全绿。提交 `feat: hand-written POSIX lexer for command interception`。
