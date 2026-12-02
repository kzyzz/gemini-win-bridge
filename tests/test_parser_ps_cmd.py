import pytest

from gwb.security import parser_cmd, parser_posix, parser_powershell
from gwb.security.lexer_posix import LexError
from gwb.security.wrappers import TooDeep

_PARSERS = {"git-bash": parser_posix, "powershell": parser_powershell, "cmd": parser_cmd}


class Ctx:
    """ParseContext stand-in (real one lands in guard.py, Task 17)."""

    def __init__(self, depth=0, max_depth=4):
        self.depth = depth
        self.max_depth = max_depth
        self.calls: list[tuple[str, str]] = []

    def parse(self, shell, text):
        if self.depth + 1 >= self.max_depth:
            raise TooDeep("nesting too deep")
        self.calls.append((shell, text))
        return _PARSERS[shell].parse(text, Ctx(self.depth + 1, self.max_depth))


def PS(s, ctx=None):
    ctx = ctx if ctx is not None else Ctx()
    return [([w.text for w in c.argv], dict(c.assigns), c.suspicious)
            for c in parser_powershell.parse(s, ctx)]


def C(s, ctx=None):
    ctx = ctx if ctx is not None else Ctx()
    return [([w.text for w in c.argv], dict(c.assigns), c.suspicious)
            for c in parser_cmd.parse(s, ctx)]


def test_ps_pipeline_semicolon():
    assert PS("Get-ChildItem | Remove-Item -Recurse x; Write-Output ok") == [
        (["Get-ChildItem"], {}, None),
        (["Remove-Item", "-Recurse", "x"], {}, None),
        (["Write-Output", "ok"], {}, None),
    ]


def test_ps_quotes_and_backtick_escape():
    assert PS("ri -r 'a b' -fo") == [(["ri", "-r", "a b", "-fo"], {}, None)]
    assert PS("rm `$HOME -r") == [(["rm", "$HOME", "-r"], {}, None)]
    assert PS("ri 'a''b'") == [(["ri", "a'b"], {}, None)]


def test_ps_env_assignment():
    assert PS('$env:GIT_EDITOR = "x"; git commit') == [
        (["x"], {"GIT_EDITOR": ""}, None),
        (["git", "commit"], {}, None),
    ]


def test_ps_plain_assignment_drops_lhs():
    assert PS("$x = Remove-Item -Recurse y") == [
        (["Remove-Item", "-Recurse", "y"], {}, None)]


def test_ps_substitution_reparsed():
    ctx = Ctx()
    cmds = parser_powershell.parse('Write-Output "$(Remove-Item -Recurse x)"', ctx)
    assert ctx.calls == [("powershell", "Remove-Item -Recurse x")]
    assert (["Remove-Item", "-Recurse", "x"], {}, None) in [
        ([w.text for w in c.argv], dict(c.assigns), c.suspicious) for c in cmds]


def test_ps_if_block_split():
    assert PS("if (Test-Path x) { rm -r y }") == [
        (["if"], {}, None),
        (["Test-Path", "x"], {}, None),
        (["rm", "-r", "y"], {}, None),
    ]


def test_ps_dot_source_suspicious():
    cmds = PS(". .\\evil.ps1")
    assert cmds[0][2] == "dot-sources a script or builds code dynamically"


def test_ps_cmd_passthrough():
    ctx = Ctx()
    parser_powershell.parse('cmd /c "del /s /q x"', ctx)
    assert ctx.calls == [("cmd", "del /s /q x")]


def test_ps_redirect_target_becomes_command():
    assert PS("Get-Content a.txt > out.log") == [
        (["Get-Content", "a.txt"], {}, None),
        (["out.log"], {}, None),
    ]


def test_ps_unterminated_quote_raises():
    with pytest.raises(LexError):
        PS("Write-Output 'unterminated")


def test_ps_unrecognized_variable_raises():
    with pytest.raises(LexError):
        PS("echo $1")
    with pytest.raises(LexError):
        PS("echo $$")


def test_cmd_separators():
    assert C("dir && del /s /q x & echo ok") == [
        (["dir"], {}, None),
        (["del", "/s", "/q", "x"], {}, None),
        (["echo", "ok"], {}, None),
    ]


def test_cmd_caret_and_quotes():
    assert C("echo ^& hi") == [(["echo", "&", "hi"], {}, None)]
    assert C('echo "a b"') == [(["echo", "a b"], {}, None)]


def test_cmd_variables_unresolved():
    assert C("echo %CD% !VAR!") == [(["echo", "", ""], {}, None)]
    assert C("echo %CD%") == [(["echo", ""], {}, None)]
    assert C("%CD% x") == [(["", "x"], {}, None)]
    assert C('"%CD%" x') == [(["", "x"], {}, None)]
    cmds = parser_cmd.parse("echo %CD% !VAR!", Ctx())
    assert cmds[0].argv[1].has_var
    assert cmds[0].argv[2].has_var
    cmds = parser_cmd.parse('"%CD%" x', Ctx())
    assert cmds[0].argv[0].has_var


def test_cmd_set_assignment():
    assert C("set GIT_EDITOR=x & git commit") == [
        ([], {"GIT_EDITOR": "x"}, None),
        (["git", "commit"], {}, None),
    ]


def test_cmd_if_block_suspicious():
    cmds = C("if exist x del /s /q y")
    assert len(cmds) == 1
    assert cmds[0][2] == "if/for block cannot be inspected"


def test_cmd_rem_and_label_dropped():
    assert C("@echo off & rem comment & :: label & dir") == [
        (["echo", "off"], {}, None),
        (["dir"], {}, None),
    ]


def test_cmd_start_powershell_passthrough():
    ctx = Ctx()
    parser_cmd.parse('start "" /min powershell -Command "rm -r x"', ctx)
    assert ctx.calls == [("powershell", "rm -r x")]


def test_cmd_call():
    ctx = Ctx()
    parser_cmd.parse("call cmd /c del /s x", ctx)
    assert ctx.calls == [("cmd", "del /s x")]
    cmds = parser_cmd.parse("call build.bat", Ctx())
    assert cmds[0].suspicious == "runs a batch file"


def test_cmd_python():
    assert C("python -m pytest") == [(["python", "-m", "pytest"], {}, None)]
