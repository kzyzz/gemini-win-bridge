import base64
import re
from dataclasses import dataclass, field

from gwb.constants import BRACE_MAX
from gwb.security.lexer_posix import LexError, Tok

_SHELLS = {"sh", "bash", "dash", "zsh", "ksh"}
_OPT_ONLY = {"nohup", "time", "command", "exec", "builtin"}
_SUDO_VALUED = {"-u", "-g", "-c", "-d", "-r", "-t", "-p", "-h", "-U", "-C", "-D", "-R", "-T"}
_ENV_VALUED = {"-u", "-c", "-s", "-a", "--unset", "--chdir", "--split-string", "--argv0"}
_PS_VALUED = {"-executionpolicy", "-inputformat", "-outputformat", "-version", "-psconsolefile",
               "-windowstyle", "-configurationname", "-custompipename", "-workingdirectory",
               "-locale", "-loglevel", "-log"}
_ASSIGN = re.compile(r"[A-Za-z_]\w*=")
_BRACE = re.compile(r"\{([^{}]*,[^{}]*)\}")


class TooDeep(Exception):
    pass


@dataclass
class Cmd:
    shell: str
    argv: list[Tok]
    assigns: dict[str, str] = field(default_factory=dict)
    redirects: list[Tok] = field(default_factory=list)
    suspicious: str | None = None


def head_name(tok: Tok) -> str:
    name = tok.text.lower().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return name[:-4] if name.endswith(".exe") else name


def brace_variants(words: list[Tok]) -> list[list[Tok]]:
    variants = [list(words)]
    for _ in range(BRACE_MAX):
        new: list[list[Tok]] = []
        changed = False
        for v in variants:
            hit = None
            for idx, w in enumerate(v):
                m = _BRACE.search(w.text)
                if m:
                    hit = (idx, m)
                    break
            if hit is None:
                new.append(v)
                continue
            idx, m = hit
            w = v[idx]
            for part in m.group(1).split(","):
                text = w.text[:m.start()] + part + w.text[m.end():]
                new.append(v[:idx] + [Tok("word", text, w.has_var, True)] + v[idx + 1:])
            changed = True
        if len(new) > BRACE_MAX:
            raise LexError("brace expansion exceeds limit")
        if not changed:
            break
        variants = new
    return variants


def _decode_encoded(body: str) -> str:
    try:
        return base64.b64decode(body.strip(), validate=True).decode("utf-16-le")
    except Exception as e:
        raise LexError("EncodedCommand is not valid base64") from e


def _ps_opt(first: str) -> str:
    if "-command".startswith(first) and len(first) >= 2:
        return "command"
    if "-encodedcommand".startswith(first) and len(first) >= 2:
        return "encoded"
    if "-file".startswith(first) and len(first) >= 2:
        return "file"
    return "flag"


def _powershell(words: list[Tok], cmd: Cmd, ctx) -> list[Cmd]:
    rest = words[1:]
    i = 0
    while i < len(rest) and rest[i].text.startswith("-") and len(rest[i].text) > 1:
        first, eq, _ = rest[i].text.lower().partition("=")
        kind = _ps_opt(first)
        if eq:
            i += 1
        elif kind == "flag":
            i += 2 if first in _PS_VALUED and i + 1 < len(rest) else 1
        else:
            body = " ".join(w.text for w in rest[i + 1:])
            if kind == "encoded":
                return ctx.parse("powershell", _decode_encoded(body))
            if kind == "file":
                return [Cmd("powershell", [], {}, list(cmd.redirects), "runs a PowerShell script file")]
            return ctx.parse("powershell", body)
    if i < len(rest):
        return [Cmd("powershell", rest, {}, list(cmd.redirects), "runs a PowerShell script file")]
    return []


def _cmd(words: list[Tok], cmd: Cmd, ctx) -> list[Cmd]:
    rest = words[1:]
    for i, w in enumerate(rest):
        if w.text.lower() in ("/c", "/k"):
            return ctx.parse("cmd", " ".join(x.text for x in rest[i + 1:]))
    return []


def expand(cmd: Cmd, ctx) -> list[Cmd]:
    variants = brace_variants(cmd.argv) if cmd.shell == "git-bash" else [cmd.argv]
    return [e for argv in variants for e in _one(Cmd(cmd.shell, argv, dict(cmd.assigns), list(cmd.redirects), cmd.suspicious), ctx)]


def _one(cmd: Cmd, ctx) -> list[Cmd]:
    words = list(cmd.argv)
    assigns = dict(cmd.assigns)

    def out(w: list[Tok], why: str | None = None) -> list[Cmd]:
        return [Cmd(cmd.shell, w, assigns, list(cmd.redirects), why if why is not None else cmd.suspicious)]

    while words:
        head = head_name(words[0])
        if cmd.shell == "git-bash" and _ASSIGN.match(words[0].text):
            k, _, v = words[0].text.partition("=")
            assigns[k.upper()] = v
            words.pop(0)
        elif cmd.shell == "cmd" and head == "set" and len(words) > 1 and "=" in words[1].text:
            k, _, v = words[1].text.partition("=")
            assigns[k.upper()] = v
            words = words[2:]
        elif head in ("sudo", "doas"):
            words.pop(0)
            while words and words[0].text.startswith("-"):
                opt = words.pop(0).text.lower()
                if opt in _SUDO_VALUED and words:
                    words.pop(0)
        elif head == "env" and cmd.shell == "git-bash":
            words.pop(0)
            while words and words[0].text.startswith("-"):
                opt = words.pop(0).text.lower()
                if opt in _ENV_VALUED and words:
                    words.pop(0)
        elif head in _OPT_ONLY and cmd.shell == "git-bash":
            words.pop(0)
            while words and words[0].text.startswith("-") and not _ASSIGN.match(words[0].text):
                words.pop(0)
        elif head in _SHELLS and cmd.shell == "git-bash":
            words.pop(0)
            if words and words[0].text.startswith("-") and "c" in words[0].text[1:] and len(words) > 1:
                return ctx.parse("git-bash", words[1].text)
            return out(words, "runs a shell script file")
        elif head in ("powershell", "pwsh"):
            return _powershell(words, cmd, ctx)
        elif head == "cmd" and any(w.text.lower() in ("/c", "/k") for w in words[1:]):
            return _cmd(words, cmd, ctx)
        elif head == "cmd":
            return out(words, "runs an interactive cmd shell")
        elif head == "call" and cmd.shell == "cmd":
            words.pop(0)
            if words and head_name(words[0]) in ("cmd", "powershell", "pwsh", "bash", "sh"):
                continue
            return out(words, "runs a batch file")
        elif head == "start" and cmd.shell == "cmd":
            words.pop(0)
            while words and (words[0].text.startswith("/") or (words[0].quoted and not words[0].text)):
                words.pop(0)
        else:
            break
    return out(words)
