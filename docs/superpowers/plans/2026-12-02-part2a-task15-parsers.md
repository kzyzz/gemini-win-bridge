# gemini-win-bridge 实施计划 · 第 2a 部分 · Task 15：命令拆分、包装器剥离、跨 shell 透传

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把词法记号拆成一条条「简单命令」（`Cmd`），剥离包装器（`bash -c`、`env`、`sudo`、`time`、`nohup`、`command`、`exec`），做花括号展开（上限 64），并把 `powershell -Command/-EncodedCommand/-File`、`cmd /c` 的内层命令交给目标 shell 的解析器（Task 16 提供）。

**Spec:** 设计文档 §5.6（POSIX 解析器、内层命令按目标 shell 再解析、深度 4 层、花括号 64）；任务书 §2.6.3。

**Files:** Create `src/gwb/security/wrappers.py`, `src/gwb/security/parser_posix.py`, `tests/test_wrappers.py`

**依赖约定：** `ctx` 是 `ParseContext`（Task 17 在 `guard.py` 实现），本任务测试里用一个最小替身：

```python
class Ctx:
    depth = 0
    def __init__(self, depth=0, max_depth=4): ...
    def parse(self, shell, text):
        if self.depth + 1 >= 4: raise TooDeep("nesting too deep")
        self.calls.append((shell, text))
        return [Cmd(shell, [Tok("word", "INNER:" + text)], {}, [])]
```

`TooDeep` 定义在 `wrappers.py`（Task 17 复用），避免循环导入。

### 完整代码：`src/gwb/security/wrappers.py`

```python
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
```

### 完整代码：`src/gwb/security/parser_posix.py`

```python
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
```

### 测试场景：`tests/test_wrappers.py`

辅助：`P(s)` = `parse(s, Ctx())`，返回 `[(cmd.shell, [w.text for w in cmd.argv], cmd.suspicious) for cmd in ...]`；`ctx.parse` 记录到 `calls`。因为 Task 16 的 PowerShell/cmd 解析器尚未存在，`Ctx.parse` 替身在非 git-bash 时返回 `Cmd(shell, [Tok("word", "INNER:" + text)])`，git-bash 时调用真实 `parser_posix.parse`（嵌套深度用 `Ctx(depth+1)`）。

- [ ] `P("npm test")` == `[("git-bash", ["npm","test"], None)]`
- [ ] `P("ls -la; rm -rf x && git status")` 得 3 条，顺序为 `ls`、`rm`、`git`
- [ ] `P("echo $(rm -rf x) | cat")` 得 3 条：`echo`、`rm -rf x`（来自 `$()`）、`cat`
- [ ] 包装器：`P("bash -c 'rm -rf x'")`、`P("sh -lc 'rm -rf x'")`、`P("sudo -u me rm -rf x")`、`P("env -i FOO=bar rm -rf x")`、`P("nohup time command exec rm -rf x")` 均只产出一条 `["rm","-rf","x"]`，无 `suspicious`
- [ ] 环境变量赋值被收集：`P("GIT_EDITOR=x git commit")` 的 cmd 为 `["git","commit"]` 且 `assigns == {"GIT_EDITOR": "x"}`
- [ ] 脚本文件：`P("bash deploy.sh")`、`P("sh")` 的 `suspicious` 为 `"runs a shell script file"`
- [ ] 花括号：`P("echo {a,b,c}")` 得 3 条 `echo a`/`echo b`/`echo c`；`P("rm -rf {a,b}")` 得 2 条 `rm -rf a`/`rm -rf b`；`P("echo {1.." + ",".join(str(i) for i in range(70)) + "}")` 抛 `LexError`
- [ ] 透传：`P("powershell -NoProfile -Command \"rm -r x\"")` → `ctx.calls == [("powershell", "rm -r x")]`，返回 1 条 `("powershell", ["INNER:rm -r x"], None)`
- [ ] `P("powershell -ExecutionPolicy Bypass -EncodedCommand <b64>")`（`<b64>` 为 `"Remove-Item x"` 的 UTF-16LE base64）→ `calls == [("powershell", "Remove-Item x")]`；`-EncodedCommand "@@@"` 抛 `LexError`
- [ ] `P("powershell -File x.ps1 -Arg y")` 与 `P("powershell x.ps1")` 的 `suspicious` 为 `"runs a PowerShell script file"`
- [ ] `P("cmd /c \"del /s /q x\"")` → `calls == [("cmd", "del /s /q x")]`；`P("cmd /k echo hi & echo bye")` → `calls == [("cmd", "echo hi")]`（bash 层先按 `&` 拆分），且 `echo bye` 自身成为一条 git-bash 命令
- [ ] 深度：`Ctx.parse` 替身对 git-bash 嵌套计数，`P("bash -c 'bash -c \"bash -c \\\"bash -c rm\\\"\"'")`（4 层）抛 `TooDeep`
- [ ] 重定向：`P("echo x > /dev/sda")` 的 cmd 为 `["echo","x"]`，`redirects[0].text == "/dev/sda"`；`P("cmd 2>&1 | cat")` 的第一条为 `["cmd"]` 且 `suspicious == "runs an interactive cmd shell"`，不出现 `["2"]` 或 `["&1"]`
- [ ] heredoc：`P("cat <<EOF\nrm -rf x\nEOF")` 只有 `["cat"]` 一条（正文不产出命令）

**实现要点：** `expand` 对每条 `Cmd` 调用 `_one`；`_one` 中包装器循环 `continue` 时要重新取 `head`。`_cmd` 找到 `/c` 或 `/k` 后把剩余词用空格拼回内层命令（引号已由词法器处理，内层会再解析一次）。

**验收：** `uv run pytest tests/test_wrappers.py tests/test_lexer_posix.py tests/test_rules.py -q` 全绿。提交 `feat: POSIX command parser, wrapper stripping and cross-shell pass-through`。
