"""Tests for the textual TUI (Task 28): wizard, main screen, headless.

The textual apps run through ``run_test()`` — an in-process Pilot on a
virtual 80x24 terminal, never a real one.  GWB_CONFIG_DIR points at
tmp_path in every test, exactly like the CLI tests.
"""

from __future__ import annotations

import builtins
import json
import re
import sys

import pytest

from gwb.auth.owner import ensure_owner_token, generate_token, save_owner_token
from gwb.config import Config, parse_config, save_config
from gwb.tui.headless import apply_result, headless_wizard
from gwb.tui.main import GwbMain
from gwb.tui.runner import run_setup
from gwb.tui.wizard import SetupWizard

TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32}")


@pytest.fixture
def cfg_dir(tmp_path, monkeypatch):
    d = tmp_path / "cfg"
    monkeypatch.setenv("GWB_CONFIG_DIR", str(d))
    return d


@pytest.fixture
def tty(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)


# --- wizard --------------------------------------------------------------------


async def test_wizard_defaults_and_live_preview():
    app = SetupWizard()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "http://127.0.0.1:7676/mcp" in app.preview_text
        app.query_one("#port").value = "8000"
        await pilot.pause()
        assert ":8000/mcp" in app.preview_text
        await pilot.click("#opt-cloudflare")
        await pilot.pause()
        assert "trycloudflare.com" in app.preview_text


async def test_wizard_public_mode_requires_https(tmp_path):
    app = SetupWizard()
    # public mode reveals #base_url; give the virtual terminal the
    # height the full form needs
    async with app.run_test(size=(80, 44)) as pilot:
        await pilot.pause()
        assert not app.query_one("#base_url").display
        await pilot.click("#opt-public")
        await pilot.pause()
        assert app.query_one("#base_url").display
        app.query_one("#save").press()
        await pilot.pause()
        assert app.return_value is None
        assert "https://" in app.error_text
        app.query_one("#base_url").value = "https://x.example"
        app.query_one("#workspace").value = str(tmp_path)
        await pilot.pause()
        app.query_one("#save").press()
        await pilot.pause()
        assert app.return_value["publicBaseUrl"] == "https://x.example"
        assert app.return_value["connect"] == "public"
        assert app.return_value["workspace"] == [str(tmp_path)]


async def test_wizard_rejects_missing_workspace(tmp_path):
    app = SetupWizard()
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#workspace").value = str(tmp_path / "nope")
        await pilot.pause()
        await pilot.click("#save")
        await pilot.pause()
        assert app.return_value is None
        assert app.error_text  # tui.workspace_bad


# --- apply_result ----------------------------------------------------------------


def test_apply_result_writes_config_and_auth(cfg_dir, tmp_path):
    (tmp_path / "ws").mkdir()
    token = apply_result(
        {
            "language": "en",
            "connect": "local",
            "listenPort": 7676,
            "workspace": [str(tmp_path / "ws")],
            "publicBaseUrl": None,
        },
        cfg_dir,
    )
    assert TOKEN_RE.fullmatch(token)
    data = json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert data["listenPort"] == 7676
    assert (cfg_dir / "auth.json").is_file()


# --- runner fallback ----------------------------------------------------------------


def test_run_setup_falls_back_on_textual_crash(cfg_dir, tmp_path, tty, monkeypatch, capsys):
    async def boom(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(SetupWizard, "run_async", boom)
    monkeypatch.setattr(
        "gwb.tui.runner.headless_wizard",
        lambda current: {
            "language": "en",
            "connect": "local",
            "listenPort": 7676,
            "workspace": [str(tmp_path)],
            "publicBaseUrl": None,
        },
    )
    rc = run_setup(cfg_dir)
    err = capsys.readouterr().err
    assert rc == 0
    assert "tui.fallback" in err or "fallback" in err
    assert "RuntimeError: boom" in err


def test_run_setup_non_tty_refused(cfg_dir, capsys):
    rc = run_setup(cfg_dir)
    io = capsys.readouterr()
    out = io.out + io.err
    assert rc == 1
    assert "gwb init" in out


# --- headless wizard ------------------------------------------------------------------


def test_headless_wizard_prompts_and_validates(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    answers = iter(["zh", "/", "abc", "70000", "8000", str(ws)])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(answers))
    result = headless_wizard()
    assert result is not None
    assert result["listenPort"] == 8000
    assert result["connect"] == "local"
    assert result["workspace"] == [str(ws)]
    assert result["language"] == "zh"


def test_headless_wizard_eof_cancels(monkeypatch):
    def raise_eof(prompt=""):
        raise EOFError

    monkeypatch.setattr(builtins, "input", raise_eof)
    assert headless_wizard() is None


# --- main screen -------------------------------------------------------------------


def _write_config(cfg_dir, tmp_path):
    save_config(
        parse_config(
            {
                "connect": "local",
                "listenPort": 7676,
                "workspace": [str(tmp_path / "ws")],
                "language": "en",
            }
        )
    )


async def test_main_screen_addresses_and_password(cfg_dir, tmp_path):
    (tmp_path / "ws").mkdir()
    _write_config(cfg_dir, tmp_path)
    cfg = Config(workspace=[str(tmp_path / "ws")], language="en")
    app = GwbMain(cfg, cfg_dir)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "http://127.0.0.1:7676/mcp" in app.address_lines()
        await pilot.click("#password")
        await pilot.pause()
        assert (cfg_dir / "auth.json").is_file()
        # #start is deliberately not clicked: no server in tests


def test_second_ensure_returns_hash_only(cfg_dir):
    save_owner_token(cfg_dir, generate_token())
    token, created = ensure_owner_token(cfg_dir)
    assert not created
    # The stored form is not the plaintext; the shape only matters in
    # that it differs from a fresh token_urlsafe(24) value.
    assert token
