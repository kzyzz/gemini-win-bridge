"""Tests for the ``gwb`` CLI (design §5.11): headless subcommands.

GWB_CONFIG_DIR points at tmp_path in every test, so nothing ever touches
the real config directory.  stdin is forced non-TTY where it matters —
the interactive branches (wizard, overwrite prompt) belong to Task 28,
and a non-TTY stdin is also what every scripted invocation sees.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

import pytest

from gwb.auth.owner import verify_token
from gwb.cli import main
from gwb.codemode import worker
from gwb.single_instance import is_pid_alive, write_pid

#: secrets.token_urlsafe(24) — always 32 characters of this alphabet.
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32}")


@pytest.fixture
def cfg_dir(tmp_path, monkeypatch):
    """Isolated config dir through the same override the config layer honors."""
    d = tmp_path / "cfg"
    monkeypatch.setenv("GWB_CONFIG_DIR", str(d))
    return d


@pytest.fixture
def no_tty(monkeypatch):
    """stdin is not a terminal, like every headless invocation."""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)


@pytest.fixture
def tty(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)


def _init_config(lang="en", ws=None):
    """The init arguments for a deterministic local-mode config."""
    args = ["init", "--connect", "local", "--language", lang, "--yes"]
    if ws is not None:
        args += ["--workspace", str(ws)]
    return args


# --- init ---------------------------------------------------------------------


def test_init_writes_config_and_prints_registration(cfg_dir, ws, no_tty, capsys):
    rc = main(
        ["init", "--workspace", str(ws), "--connect", "local",
         "--language", "zh", "--yes"]
    )
    assert rc == 0
    data = json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert data["connect"] == "local"
    assert data["workspace"] == [str(ws)]

    out = capsys.readouterr().out
    assert "/mcp" in out
    match = TOKEN_RE.search(out)
    assert match is not None  # the owner password, printed exactly once
    assert "Client ID" in out  # registration steps mention it

    auth_text = (cfg_dir / "auth.json").read_text(encoding="utf-8")
    auth = json.loads(auth_text)
    assert auth["ownerToken"].startswith("pbkdf2$")
    assert match.group(0) not in auth_text  # D5: never the plaintext


def test_init_twice_keeps_owner_token(cfg_dir, ws, no_tty, capsys):
    args = ["init", "--workspace", str(ws), "--connect", "local",
            "--language", "zh", "--yes"]
    assert main(args) == 0
    TOKEN_RE.search(capsys.readouterr().out)  # first run: password shown
    auth_before = (cfg_dir / "auth.json").read_text(encoding="utf-8")

    assert main(args) == 0
    out = capsys.readouterr().out
    assert "/mcp" in out  # the MCP address is printed again
    assert "仅显示一次" not in out  # but the password is not re-printed
    assert (cfg_dir / "auth.json").read_text(encoding="utf-8") == auth_before


def test_init_repeated_workspace_flag(cfg_dir, tmp_path, no_tty):
    a, b = tmp_path / "a", tmp_path / "b"
    rc = main(["init", "--workspace", str(a), "--workspace", str(b),
               "--connect", "local", "--language", "en", "--yes"])
    assert rc == 0
    data = json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert data["workspace"] == [str(a), str(b)]


def test_init_refuses_overwrite_without_yes(cfg_dir, ws, no_tty, capsys):
    args = ["init", "--workspace", str(ws), "--connect", "local",
            "--language", "en"]
    assert main([*args, "--yes"]) == 0
    before = (cfg_dir / "config.json").read_text(encoding="utf-8")
    capsys.readouterr()

    # stdin is not a TTY, so the overwrite prompt cannot be answered.
    assert main(args) == 1
    assert "overwrite" in capsys.readouterr().out
    assert (cfg_dir / "config.json").read_text(encoding="utf-8") == before


def test_init_dispatches_to_setup_when_tty_and_no_config(
    cfg_dir, tty, monkeypatch
):
    calls = []
    monkeypatch.setattr("gwb.cli.cmd_setup", lambda args: calls.append(args) or 0)
    assert main(["init"]) == 0
    assert len(calls) == 1
    assert not (cfg_dir / "config.json").exists()  # the wizard owns that


# --- config -------------------------------------------------------------------


def test_config_subcommands(cfg_dir, no_tty, capsys):
    assert main(["config", "set", "shell=cmd"]) == 0
    assert main(["config", "set", "listenPort=7800"]) == 0

    assert main(["config", "set", "bogus=1"]) == 1
    assert "listenPort" in capsys.readouterr().out  # valid keys are listed

    assert main(["config", "set", "shell=zsh"]) == 1
    assert "ConfigError" in capsys.readouterr().out

    assert main(["config", "show"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["shell"] == "cmd"
    assert shown["listenPort"] == 7800

    assert main(["config", "path"]) == 0
    assert "config.json" in capsys.readouterr().out


# --- password -------------------------------------------------------------------


def test_password_set_then_generate(cfg_dir, no_tty, capsys):
    assert main(["password", "--set", "first-password"]) == 0
    stored = json.loads(
        (cfg_dir / "auth.json").read_text(encoding="utf-8")
    )["ownerToken"]
    assert stored.startswith("pbkdf2$")
    assert verify_token("first-password", stored)

    assert main(["password", "--set", "abc123"]) == 0
    updated = json.loads(
        (cfg_dir / "auth.json").read_text(encoding="utf-8")
    )["ownerToken"]
    assert updated != stored  # the hash moved to the new password
    assert verify_token("abc123", updated)

    assert main(["password"]) == 0
    match = TOKEN_RE.search(capsys.readouterr().out)
    assert match is not None
    assert match.group(0) != "abc123"
    generated = json.loads(
        (cfg_dir / "auth.json").read_text(encoding="utf-8")
    )["ownerToken"]
    assert verify_token(match.group(0), generated)


# --- url ------------------------------------------------------------------------


def test_url_local(cfg_dir, no_tty, capsys):
    assert main(_init_config()) == 0
    capsys.readouterr()
    assert main(["url"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out == [
        "http://127.0.0.1:7676/mcp",
        "Readonly: http://127.0.0.1:7676/mcp/readonly",
    ]


def test_url_public(cfg_dir, no_tty, capsys):
    assert main(["config", "set", "publicBaseUrl=https://x.example"]) == 0
    assert main(["config", "set", "connect=public"]) == 0
    capsys.readouterr()
    assert main(["url"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out == [
        "https://x.example/mcp",
        "Readonly: https://x.example/mcp/readonly",
    ]


def test_url_cloudflare_without_pid_file(cfg_dir, no_tty, capsys):
    assert main(["init", "--connect", "cloudflare", "--language", "en",
                 "--yes"]) == 0
    capsys.readouterr()
    assert main(["url"]) == 1
    assert "serve" in capsys.readouterr().out  # hint: start gwb serve first


# --- status / stop ---------------------------------------------------------------


def test_status_and_stop_without_pid_file(cfg_dir, no_tty, capsys):
    assert main(_init_config()) == 0
    capsys.readouterr()

    assert main(["status"]) == 1
    assert "not running" in capsys.readouterr().out

    assert main(["stop"]) == 1


def test_status_reports_running_server(cfg_dir, no_tty, capsys):
    assert main(_init_config()) == 0
    capsys.readouterr()
    write_pid(
        cfg_dir / "server.pid",
        {"pid": os.getpid(), "port": 7676, "connect": "local",
         "public_url": None, "started": 1.0},
    )
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert str(os.getpid()) in out
    assert "7676" in out
    assert "local" in out


def test_stop_kills_recorded_server_and_clears_pid(cfg_dir, no_tty, capsys):
    assert main(_init_config()) == 0
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"]
    )
    try:
        write_pid(
            cfg_dir / "server.pid",
            {"pid": proc.pid, "port": 7676, "connect": "local",
             "public_url": None, "started": 1.0},
        )
        capsys.readouterr()
        assert main(["stop"]) == 0
        assert not (cfg_dir / "server.pid").exists()
        assert not is_pid_alive(proc.pid)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)


# --- entry-point dispatch ----------------------------------------------------------


def test_code_mode_worker_dispatch(monkeypatch):
    calls = []
    monkeypatch.setattr("gwb.codemode.worker.run", lambda: calls.append(True))
    assert main(["--code-mode-worker"]) == 0
    assert calls == [True]  # handled before any argument parsing


def test_no_arguments_without_tty_prints_init_hint(cfg_dir, no_tty, capsys):
    assert main([]) == 1
    assert "gwb init" in capsys.readouterr().out


def test_no_arguments_with_tty_dispatches_to_setup(cfg_dir, tty, monkeypatch):
    calls = []
    monkeypatch.setattr("gwb.cli.cmd_setup", lambda args: calls.append(args) or 0)
    assert main([]) == 0
    assert len(calls) == 1


def test_workspace_cli_list_add_remove(cfg_dir, tmp_path, capsys, monkeypatch):
    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir()
    ws2.mkdir()
    assert main(["init", "--workspace", str(ws1), "--yes"]) == 0
    capsys.readouterr()

    assert main(["workspace", "list"]) == 0
    assert str(ws1.resolve()) in capsys.readouterr().out

    monkeypatch.chdir(ws2)
    assert main(["workspace", "add", "."]) == 0
    out = capsys.readouterr().out
    assert str(ws1.resolve()) in out
    from gwb.files.paths import resolve_real
    assert resolve_real(str(ws2)) in out

    assert main(["workspace", "remove", str(ws1)]) == 0
    out = capsys.readouterr().out
    assert str(ws1.resolve()) not in out
    assert resolve_real(str(ws2)) in out

    # Cannot remove the last remaining workspace root.
    assert main(["workspace", "remove", str(ws2)]) == 1
