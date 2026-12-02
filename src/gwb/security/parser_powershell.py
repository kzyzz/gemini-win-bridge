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
