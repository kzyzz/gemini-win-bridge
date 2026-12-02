from gwb.security.lexer_posix import Tok, lex
from gwb.security.wrappers import Cmd, expand

_SEPS = {";", ";;", ";&", "&", "&&", "||", "|", "|&", "\n", "(", ")"}
_HEREDOC = {"<<", "<<-"}


def parse(text: str, ctx) -> list[Cmd]:
    toks = lex(text)
    cmds: list[Cmd] = []
    words: list[Tok] = []
    redirects: list[Tok] = []

    def flush() -> None:
        if words:
            cmds.append(Cmd("git-bash", list(words), {}, list(redirects)))
        words.clear()
        redirects.clear()

    i = 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "subst":
            flush()
            cmds.extend(ctx.parse("git-bash", t.text))
        elif t.kind == "op":
            if t.text in _HEREDOC:
                i += 1
            elif t.text not in _SEPS and i + 1 < len(toks) and toks[i + 1].kind == "word":
                redirects.append(toks[i + 1])
                i += 1
            else:
                flush()
        else:
            words.append(t)
        i += 1
    flush()
    return [e for c in cmds for e in expand(c, ctx)]
