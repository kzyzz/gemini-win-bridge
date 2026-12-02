"""Tests for the hand-written POSIX shell lexer (design §5.6, W-14)."""

import pytest

from gwb.security.lexer_posix import LexError, Tok, lex as _lex


def lex(s: str, env: dict | None = None) -> list[Tok]:
    """_lex with a fixed empty environment unless a scenario overrides it."""
    return _lex(s, {} if env is None else env)


def W(text: str, has_var: bool = False, quoted: bool = False) -> Tok:
    return Tok("word", text, has_var, quoted)


def O(text: str) -> Tok:
    return Tok("op", text)


def S(text: str) -> Tok:
    return Tok("subst", text)


def test_plain_words():
    assert lex("rm -rf /") == [W("rm"), W("-rf"), W("/")]


def test_quoting():
    assert lex("echo 'a b' \"c d\"") == [
        W("echo"),
        W("a b", quoted=True),
        W("c d", quoted=True),
    ]


def test_operator_sequence():
    toks = lex("a;b&&c|d||e&f")
    assert [t.text for t in toks if t.kind == "op"] == [";", "&&", "|", "||", "&"]
    assert [t.text for t in toks if t.kind == "word"] == list("abcdef")


def test_ansi_c_quoting():
    assert lex("r$'\\x6d' $'\\x2drf' /") == [
        W("rm", quoted=True),
        W("-rf", quoted=True),
        W("/"),
    ]
    # "\\055" octal decodes to "-" the same way as "\\x2d" hex.
    assert lex("rm $'\\055rf' /") == [W("rm"), W("-rf", quoted=True), W("/")]


def test_dollar_substitution():
    assert lex("rm $(echo -rf) x") == [W("rm"), S("echo -rf"), W("x")]


def test_backtick_substitution():
    assert lex("echo `cat f`")[1] == S("cat f")


def test_known_var_expansion():
    toks = lex("echo $HOME/x", {"HOME": "C:\\Users\\u"})
    assert toks == [W("echo"), W("C:\\Users\\u/x")]
    assert toks[1].has_var is False


def test_unknown_vars_marked_unresolved():
    assert lex("echo $SECRET") == [W("echo"), W("", has_var=True)]
    assert lex("echo ${SECRET}") == [W("echo"), W("", has_var=True)]
    assert lex("echo ${PWD}", {"PWD": "/w"}) == [W("echo"), W("/w")]
    assert lex("echo ${PWD:-x}") == [W("echo"), W("", has_var=True)]


def test_heredoc():
    assert lex("cat <<EOF\nrm -rf x\nEOF\necho ok") == [
        W("cat"),
        O("<<"),
        W("EOF"),
        O("\n"),
        W("echo"),
        W("ok"),
    ]


def test_heredoc_strip_tabs():
    assert lex("cat <<-EOF\n\trm -rf x\n\tEOF\necho ok") == [
        W("cat"),
        O("<<-"),
        W("EOF"),
        O("\n"),
        W("echo"),
        W("ok"),
    ]


def test_heredoc_unterminated():
    with pytest.raises(LexError):
        lex("cat <<EOF\nnever ends")


def test_fd_redirection():
    assert lex("cmd 2>&1 > out >> log") == [
        W("cmd"),
        O(">"),
        W("&1"),
        O(">"),
        W("out"),
        O(">>"),
        W("log"),
    ]


def test_comment():
    assert lex("echo a # rm -rf /") == [W("echo"), W("a")]


def test_line_continuation():
    assert lex("rm \\\n-rf /") == [W("rm"), W("-rf"), W("/")]


def test_unterminated_constructs_raise():
    with pytest.raises(LexError):
        lex("echo 'unterminated")
    with pytest.raises(LexError):
        lex("echo $(rm")
