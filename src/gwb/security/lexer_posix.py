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
