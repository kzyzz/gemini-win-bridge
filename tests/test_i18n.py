"""Tests for gwb.i18n: catalog shape and t() behavior."""

import pytest

from gwb.i18n import MESSAGES, t


def test_language_tables_have_identical_keys():
    assert set(MESSAGES["zh"]) == set(MESSAGES["en"])
    assert len(MESSAGES["en"]) >= 45


def test_missing_key_returns_key_name():
    assert t("missing.key", "zh") == "missing.key"


def test_formatting_substitutes_placeholders():
    s = t("serve.listening", "en", host="127.0.0.1", port=7676, url="http://127.0.0.1:7676")
    assert "7676" in s
    assert "{" not in s


def test_missing_placeholder_returns_unformatted_text():
    s = t("serve.listening", "en")
    assert s == MESSAGES["en"]["serve.listening"]


def test_unknown_language_raises():
    with pytest.raises(ValueError):
        t("cli.no_config", "fr")


def test_all_placeholder_keys_format_cleanly():
    cases = [
        ("serve.listening", {"host": "h", "port": 1, "url": "u"}),
        ("serve.port_taken", {"port": 1, "next": 2}),
        ("serve.all_ports_busy", {"start": 1, "end": 2}),
        ("serve.tunnel_url", {"url": "u"}),
        ("cli.already_running", {"pid": 42}),
        ("init.done", {"path": "p"}),
        ("init.password_once", {"token": "tok"}),
        ("tool.claimed", {"path": "p", "session": "s"}),
        ("tool.dangerous", {"reason": "r", "url": "u", "id": "i"}),
        ("tool.call_limit", {"limit": 64}),
    ]
    for lang in ("en", "zh"):
        for key, kw in cases:
            s = t(key, lang, **kw)
            assert "{" not in s, (lang, key, s)


def test_no_exclamation_marks():
    for lang, table in MESSAGES.items():
        for key, text in table.items():
            assert "!" not in text, (lang, key)
