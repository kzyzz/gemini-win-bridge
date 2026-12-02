"""Tests for ``gwb doctor`` (design §5.11): the health checks and the report.

Every run_doctor call also exercises the python and config_dir checks;
the focused tests below pick the single check the brief's scenario is
about out of the returned list.  GWB_CONFIG_DIR points at tmp_path so
the config_dir probe writes nowhere real.
"""

from __future__ import annotations

import shutil
import socket
import sys

import pytest

from gwb.commands.runner import resolve_shell
from gwb.config import Config
from gwb.doctor import Check, format_report, run_doctor


@pytest.fixture
def cfg_dir(tmp_path, monkeypatch):
    d = tmp_path / "cfg"
    monkeypatch.setenv("GWB_CONFIG_DIR", str(d))
    return d


def _check(checks, name):
    return {c.name: c for c in checks}[name]


def test_shell_check_passes_with_git_bash_when_present(cfg_dir):
    if resolve_shell("git-bash") is None:
        pytest.skip("Git Bash is not installed on this machine")
    assert _check(run_doctor(Config(shell="git-bash")), "shell").ok


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe is Windows-only")
def test_shell_check_passes_with_cmd_on_windows(cfg_dir):
    assert _check(run_doctor(Config(shell="cmd")), "shell").ok


def test_tunnel_check_fails_when_cloudflared_absent(cfg_dir, monkeypatch):
    real_which = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: None if name == "cloudflared" else real_which(name),
    )
    check = _check(run_doctor(Config(connect="cloudflare")), "tunnel")
    assert not check.ok
    assert "winget install Cloudflare.cloudflared" in check.fix


def test_workspace_check_missing_dir_fails(cfg_dir, tmp_path):
    gone = tmp_path / "definitely-not-here"
    check = _check(run_doctor(Config(workspace=[str(gone)])), "workspace")
    assert not check.ok
    assert str(gone) in check.detail
    assert "workspace=" in check.fix


def test_workspace_check_existing_dir_passes(cfg_dir, tmp_path):
    check = _check(run_doctor(Config(workspace=[str(tmp_path)])), "workspace")
    assert check.ok


def test_port_check_reports_busy_port_as_ok(cfg_dir):
    # Hold a port on loopback, then point the check at it: busy is not a
    # failure — serve scans upward — but the detail must say so.
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    try:
        port = holder.getsockname()[1]
        check = _check(
            run_doctor(Config(listen_port=port, language="zh")), "port"
        )
        assert check.ok
        assert "占用" in check.detail
    finally:
        holder.close()


def test_format_report_marks_failures_and_summarizes():
    checks = [
        Check("python", True, "3.12.0"),
        Check("shell", False, "git-bash: not installed", "winget install Git.Git"),
    ]
    report = format_report(checks, "en")
    assert "ok   python" in report
    assert "FAIL shell" in report
    assert "winget install Git.Git" in report
    assert "1/2 OK" in report.strip().splitlines()[-1]

    ok_report = format_report([Check("python", True, "3.12.0")], "en")
    assert "FAIL" not in ok_report
    assert "OK" in ok_report.strip().splitlines()[-1]
