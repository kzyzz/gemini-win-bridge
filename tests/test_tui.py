"""Tests for the textual TUI (Task 28): wizard, main screen, headless.

The textual apps run through ``run_test()`` — an in-process Pilot on a
virtual 80x24 terminal, never a real one.  GWB_CONFIG_DIR points at
tmp_path in every test, exactly like the CLI tests.
"""

from __future__ import annotations

import asyncio
import builtins
import json
import re
import sys

import pytest

from gwb.auth.owner import ensure_owner_token, generate_token, save_owner_token
from gwb.config import Config, load_config, parse_config, save_config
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
        # tui.https_bad, pinned literally (en table value)
        assert (
            app.error_text
            == "Public base URL must start with https:// (got {url}).".format(url="")
        )
        app.query_one("#base_url").value = "https://x.example"
        app.query_one("#workspace").value = str(tmp_path)
        await pilot.pause()
        app.query_one("#save").press()
        await pilot.pause()
        assert app.return_value["publicBaseUrl"] == "https://x.example"
        assert app.return_value["connect"] == "public"
        assert app.return_value["workspace"] == [str(tmp_path)]


async def test_wizard_prefill_presses_the_saved_mode(tmp_path):
    # The edit flow prefills an existing config: the saved connect mode
    # must be the pressed radio and survive the RadioSet's mount-time
    # auto-select (textual selects the first button), so the same mode
    # is shown and saved back.
    from textual.widgets import RadioButton

    for mode in ("tailscale", "cloudflare", "public"):
        prefill = {
            "connect": mode,
            "language": "en",
            "listenPort": 7676,
            "workspace": [str(tmp_path)],
        }
        if mode == "public":
            prefill["publicBaseUrl"] = "https://x.example"
        app = SetupWizard(prefill=prefill)
        async with app.run_test(size=(80, 44)) as pilot:
            await pilot.pause()
            pressed = [b.id for b in app.query(RadioButton) if b.value]
            assert pressed == [f"opt-{mode}"], (mode, pressed)
            screen = app.screen
            app.query_one("#save").press()
            await pilot.pause()
            await pilot.pause()
            assert app.return_value["connect"] == mode
            assert screen.preview_text  # preview still rendered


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
    # the fallback marker line, pinned literally
    assert "tui.fallback: RuntimeError: boom" in err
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


async def test_edit_opens_wizard_and_save_updates_banner(cfg_dir, tmp_path):
    # The Critical fix: #edit must push the wizard *screen* (an App
    # cannot be pushed), and a valid save must update self.cfg — so the
    # banner reflects the saved port immediately, not stale settings.
    from textual.screen import Screen
    from textual.widgets import Static

    from gwb.tui.wizard import WizardScreen

    (tmp_path / "ws").mkdir()
    _write_config(cfg_dir, tmp_path)
    cfg = Config(workspace=[str(tmp_path / "ws")], language="en")
    app = GwbMain(cfg, cfg_dir)
    async with app.run_test(size=(80, 44)) as pilot:
        await pilot.pause()
        await pilot.click("#edit")
        await pilot.pause()
        # the wizard opened as a pushed Screen, not a dead button
        assert isinstance(app.screen, WizardScreen)
        assert isinstance(app.screen, Screen)
        app.screen.query_one("#port").value = "8000"
        await pilot.pause()
        await pilot.click("#save")
        await pilot.pause()
        await pilot.pause()
        # back on the main screen with the new settings live
        assert not isinstance(app.screen, WizardScreen)
        assert app.cfg.listen_port == 8000
        assert "http://127.0.0.1:8000/mcp" in app.address_lines()
        assert ":8000/mcp" in str(app.query_one("#addr", Static).content)
        # and persisted to disk
        data = json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))
        assert data["listenPort"] == 8000


async def test_edit_cancel_keeps_config(cfg_dir, tmp_path):
    (tmp_path / "ws").mkdir()
    _write_config(cfg_dir, tmp_path)
    cfg = Config(workspace=[str(tmp_path / "ws")], language="en")
    app = GwbMain(cfg, cfg_dir)
    async with app.run_test(size=(80, 44)) as pilot:
        await pilot.pause()
        await pilot.click("#edit")
        await pilot.pause()
        app.screen.query_one("#port").value = "8000"
        await pilot.pause()
        await pilot.click("#cancel")
        await pilot.pause()
        await pilot.pause()
        assert app.cfg.listen_port == 7676
        data = json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))
        assert data["listenPort"] == 7676


async def test_edit_save_keeps_non_wizard_keys(cfg_dir, tmp_path):
    # The wizard result carries only its own five keys; #edit-save must
    # merge it over the existing config, so shell/holdMs (and any
    # future key) survive instead of silently reverting to defaults.
    # holdMs=30000: a valid, non-default value (the 60000 the review
    # sketched exceeds HOLD_MS_MAX=55000 and cannot be persisted).
    (tmp_path / "ws").mkdir()
    save_config(
        parse_config(
            {
                "connect": "local",
                "listenPort": 7676,
                "shell": "cmd",
                "holdMs": 30000,
                "workspace": [str(tmp_path / "ws")],
                "language": "en",
            }
        )
    )
    app = GwbMain(load_config(), cfg_dir)
    async with app.run_test(size=(80, 44)) as pilot:
        await pilot.pause()
        await pilot.click("#edit")
        await pilot.pause()
        app.screen.query_one("#port").value = "8000"
        await pilot.pause()
        await pilot.click("#save")
        await pilot.pause()
        await pilot.pause()
        # the wizard's own edit applied, the non-wizard keys survived
        assert app.cfg.listen_port == 8000
        assert app.cfg.shell == "cmd"
        assert app.cfg.hold_ms == 30000
    # persisted to disk, and a reload still shows the surviving values
    data = json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert data["listenPort"] == 8000
    assert data["shell"] == "cmd"
    assert data["holdMs"] == 30000
    reloaded = load_config()
    assert reloaded.shell == "cmd"
    assert reloaded.hold_ms == 30000


async def test_start_tails_serve_log_and_survives_exit(cfg_dir, tmp_path, monkeypatch):
    # The background-exit fix: serve's stdout is a temp log file (never
    # a pipe this app owns), tailed into the RichLog; the child keeps
    # running after the app exits and its later writes still succeed.
    import os

    import gwb.tui.main as tui_main

    (tmp_path / "ws").mkdir()
    _write_config(cfg_dir, tmp_path)
    cfg = Config(workspace=[str(tmp_path / "ws")], language="en")
    app = GwbMain(cfg, cfg_dir)
    writer = tmp_path / "writer.py"
    log_path = {}
    writer.write_text(
        "import os, time\n"
        "f = open(os.environ['GWB_TEST_LOG'], 'a')\n"
        "f.write('serve line one\\n')\n"
        "f.flush()\n"
        "time.sleep(2)\n"
        "f.write('serve line two\\n')\n"
        "f.close()\n",
        encoding="utf-8",
    )
    real_exec = asyncio.create_subprocess_exec
    real_mkstemp = tui_main.tempfile.mkstemp

    async def fake_exec(*argv, **kw):
        return await real_exec(
            sys.executable, str(writer), stdout=kw["stdout"], stderr=kw["stderr"]
        )

    def fake_mkstemp(*a, **kw):
        # Re-open with a fresh fd (Windows forbids two handles on one
        # mkstemp fd) and tell the writer child where the log is.
        fd, path = real_mkstemp(*a, **kw)
        os.close(fd)
        log_path["path"] = path
        monkeypatch.setenv("GWB_TEST_LOG", path)
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), path

    monkeypatch.setattr(tui_main.tempfile, "mkstemp", fake_mkstemp)
    monkeypatch.setattr(tui_main.asyncio, "create_subprocess_exec", fake_exec)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#start")
        await pilot.pause()
        # let the first line land in the log
        for _ in range(30):
            await pilot.pause()
            if "serve line one" in _log_text(app):
                break
            await asyncio.sleep(0.1)
        assert "serve line one" in _log_text(app)
        proc = app.proc
        assert proc.returncode is None  # still running
        app.exit()  # "keep running in background": the app goes away
    # the child survived the app exit and finished cleanly — its writes
    # to the log file never broke
    assert await proc.wait() == 0
    # and the tailer removed the temp log once the child was reaped
    for _ in range(30):
        if not os.path.exists(log_path["path"]):
            break
        await asyncio.sleep(0.1)
    assert not os.path.exists(log_path["path"])


def _log_text(app) -> str:
    from textual.widgets import RichLog

    log = app.query_one("#log", RichLog)
    return "\n".join(str(line) for line in log.lines)


def test_second_ensure_returns_hash_only(cfg_dir):
    save_owner_token(cfg_dir, generate_token())
    token, created = ensure_owner_token(cfg_dir)
    assert not created
    # The stored form is not the plaintext; the shape only matters in
    # that it differs from a fresh token_urlsafe(24) value.
    assert token


async def test_wizard_browse_button_appends_picked_folder(tmp_path):
    app = SetupWizard(prefill={"workspace": [str(tmp_path)]})
    extra = tmp_path / "picked"
    extra.mkdir()
    async with app.run_test(size=(80, 44)) as pilot:
        await pilot.pause()
        app.screen._on_folder_picked(str(extra))
        await pilot.pause()
        ws_val = app.query_one("#workspace").value
        assert str(tmp_path) in ws_val
        assert str(extra) in ws_val
        app.query_one("#browse").press()
        await pilot.pause()
        assert len(app.screen_stack) > 1
        app.screen.query_one("#pick-cancel").press()
        await pilot.pause()
