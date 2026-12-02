import base64

import pytest

from gwb.security import parser_posix
from gwb.security.lexer_posix import LexError, Tok
from gwb.security.parser_posix import parse
from gwb.security.wrappers import Cmd, TooDeep


class Ctx:
    """Minimal ParseContext stand-in (real one lands in guard.py, Task 17)."""

    def __init__(self, depth=0, max_depth=4):
        self.depth = depth
        self.max_depth = max_depth
        self.calls: list[tuple[str, str]] = []

    def parse(self, shell, text):
        if self.depth + 1 >= self.max_depth:
            raise TooDeep("nesting too deep")
        self.calls.append((shell, text))
        if shell == "git-bash":
            return parser_posix.parse(text, Ctx(self.depth + 1, self.max_depth))
        return [Cmd(shell, [Tok("word", "INNER:" + text)], {}, [])]


def P(s, ctx=None):
    ctx = ctx if ctx is not None else Ctx()
    cmds = parse(s, ctx)
    return [(c.shell, [w.text for w in c.argv], c.suspicious) for c in cmds]


def P_full(s):
    ctx = Ctx()
    cmds = parse(s, ctx)
    return ctx, cmds


def test_simple_command():
    assert P("npm test") == [("git-bash", ["npm", "test"], None)]


def test_separators_split_commands():
    cmds = P("ls -la; rm -rf x && git status")
    assert cmds == [("git-bash", ["ls", "-la"], None),
                    ("git-bash", ["rm", "-rf", "x"], None),
                    ("git-bash", ["git", "status"], None)]


def test_command_substitution():
    cmds = P("echo $(rm -rf x) | cat")
    assert [c[1] for c in cmds] == [["echo"], ["rm", "-rf", "x"], ["cat"]]


@pytest.mark.parametrize("s", [
    "bash -c 'rm -rf x'",
    "sh -lc 'rm -rf x'",
    "sudo -u me rm -rf x",
    "env -i FOO=bar rm -rf x",
    "nohup time command exec rm -rf x",
])
def test_wrappers_stripped(s):
    assert P(s) == [("git-bash", ["rm", "-rf", "x"], None)]


def test_assignments_collected():
    ctx, cmds = P_full("GIT_EDITOR=x git commit")
    assert cmds[0].argv and [w.text for w in cmds[0].argv] == ["git", "commit"]
    assert cmds[0].assigns == {"GIT_EDITOR": "x"}


@pytest.mark.parametrize("s", ["bash deploy.sh", "sh"])
def test_shell_script_file(s):
    cmds = P(s)
    assert len(cmds) == 1
    assert cmds[0][2] == "runs a shell script file"


def test_brace_expansion_words():
    cmds = P("echo {a,b,c}")
    assert cmds == [("git-bash", ["echo", "a"], None),
                    ("git-bash", ["echo", "b"], None),
                    ("git-bash", ["echo", "c"], None)]


def test_brace_expansion_rm():
    cmds = P("rm -rf {a,b}")
    assert cmds == [("git-bash", ["rm", "-rf", "a"], None),
                    ("git-bash", ["rm", "-rf", "b"], None)]


def test_brace_expansion_limit():
    with pytest.raises(LexError):
        P("echo {1.." + ",".join(str(i) for i in range(70)) + "}")


def test_powershell_command_passthrough():
    ctx = Ctx()
    cmds = parse("powershell -NoProfile -Command \"rm -r x\"", ctx)
    assert ctx.calls == [("powershell", "rm -r x")]
    assert [(c.shell, [w.text for w in c.argv], c.suspicious) for c in cmds] == [
        ("powershell", ["INNER:rm -r x"], None)]


def test_powershell_encoded_command():
    body = base64.b64encode("Remove-Item x".encode("utf-16-le")).decode()
    ctx = Ctx()
    parse(f"powershell -ExecutionPolicy Bypass -EncodedCommand {body}", ctx)
    assert ctx.calls == [("powershell", "Remove-Item x")]
    with pytest.raises(LexError):
        parse('powershell -EncodedCommand "@@"', Ctx())


@pytest.mark.parametrize("s", ["powershell -File x.ps1 -Arg y", "powershell x.ps1"])
def test_powershell_script_file(s):
    cmds = P(s)
    assert len(cmds) == 1
    assert cmds[0][2] == "runs a PowerShell script file"


def test_cmd_c_passthrough():
    ctx = Ctx()
    cmds = parse("cmd /c \"del /s /q x\"", ctx)
    assert ctx.calls == [("cmd", "del /s /q x")]
    assert len(cmds) == 1
    assert cmds[0].shell == "cmd"


def test_cmd_k_splits_after_ampersand():
    ctx = Ctx()
    cmds = parse("cmd /k echo hi & echo bye", ctx)
    assert ctx.calls == [("cmd", "echo hi")]
    texts = [(c.shell, [w.text for w in c.argv]) for c in cmds]
    assert ("cmd", ["INNER:echo hi"]) in texts
    assert ("git-bash", ["echo", "bye"]) in texts


def test_nesting_too_deep():
    with pytest.raises(TooDeep):
        P("bash -c 'bash -c \"bash -c \\\"bash -c rm\\\"\"'")


def test_redirects_collected():
    ctx, cmds = P_full("echo x > /dev/sda")
    assert [w.text for w in cmds[0].argv] == ["echo", "x"]
    assert cmds[0].redirects[0].text == "/dev/sda"


def test_fd_redirect_is_not_argv():
    cmds = P("cmd 2>&1 | cat")
    assert cmds[0][1] == ["cmd"]
    assert cmds[0][2] == "runs an interactive cmd shell"
    for _shell, argv, _s in cmds:
        assert "2" not in argv and "&1" not in argv


def test_heredoc_body_not_parsed():
    cmds = P("cat <<EOF\nrm -rf x\nEOF")
    assert cmds == [("git-bash", ["cat"], None)]
