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
