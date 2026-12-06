"""Tests for B-08 (global emergency read-only stop) and B-09 (workspace v2)."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from gwb.auth.owner import load_owner_hash, save_owner_token
from gwb.cli import main
from gwb.config import PERMISSION_MODES, Config, load_config, save_config
from gwb.context import make_context
from gwb.files.access import validate_workspace_root
from gwb.files.paths import resolve_real
from gwb.server.app import build_server
from gwb.web.cookies import CSRF_COOKIE
from gwb.web.pages import web_routes
from conftest import short_path_of


@pytest.mark.anyio
async def test_emergency_readonly_blocks_all_writes_across_permission_modes(ws):
    target = ws / "f.txt"
    target.write_text("orig", encoding="utf-8")

    for mode in PERMISSION_MODES:
        cfg = Config(workspace=[str(ws)], permission_mode=mode, emergency_readonly=True)
        ctx = make_context(cfg)
        _, disp = build_server(ctx)

        _, err_w = await disp.call(
            "write_file", {"Path": str(ws / "new.txt"), "Content": "x"}
        )
        assert err_w
        _, err_e = await disp.call(
            "edit_file", {"Path": str(target), "Target": "orig", "Replacement": "new"}
        )
        assert err_e
        _, err_c = await disp.call(
            "run_command", {"CommandLine": "echo hi", "toolSummary": "echo"}
        )
        assert err_c
        # Read-only tools keep working.
        blocks_r, err_r = await disp.call("read_file", {"Path": str(target)})
        assert not err_r
        assert "orig" in blocks_r[0]["text"]


def test_emergency_readonly_cli_and_web_two_step(ws, tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("GWB_CONFIG_DIR", str(cfg_dir))
    save_owner_token(cfg_dir, "pw")
    cfg = Config(workspace=[str(ws)])
    save_config(cfg)

    assert main(["stop-writes"]) == 0
    assert load_config().emergency_readonly is True

    assert main(["resume-writes"]) == 0
    assert load_config().emergency_readonly is False

    ctx = make_context(cfg)
    app = Starlette(
        routes=web_routes(
            ctx, cfg, owner_hash=load_owner_hash(cfg_dir), csrf_secret=b"k" * 32
        )
    )
    client = TestClient(app)
    client.post("/web/login", data={"password": "pw", "next": "/web"})
    csrf = client.cookies[CSRF_COOKIE]

    # Step 1: without confirm_emergency=1 shows confirmation page.
    r1 = client.post(
        "/web/emergency",
        data={"action": "stop", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert r1.status_code == 200
    assert "Confirm Emergency" in r1.text
    assert ctx.config.emergency_readonly is False

    # Step 2: with confirm_emergency=1 enables emergency stop & persists.
    r2 = client.post(
        "/web/emergency",
        data={"action": "stop", "confirm_emergency": "1", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    assert ctx.config.emergency_readonly is True
    assert load_config().emergency_readonly is True


def test_workspace_v2_normalizes_and_rejects_sensitive(ws, tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("GWB_CONFIG_DIR", str(cfg_dir))

    # Rejects config_dir itself as a workspace root.
    cfg_dir.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match="sensitive"):
        validate_workspace_root(str(cfg_dir), cfg_dir)

    # Rejects .ssh under USERPROFILE.
    fake_home = tmp_path / "home"
    ssh = fake_home / ".ssh"
    ssh.mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    with pytest.raises(ValueError, match="sensitive"):
        validate_workspace_root(str(ssh), cfg_dir)

    # Normalizes 8.3 short name and junction (Windows).
    long_dir = tmp_path / "long directory name"
    long_dir.mkdir()
    if sys.platform == "win32":
        short = short_path_of(str(long_dir))
        assert validate_workspace_root(short, cfg_dir) == resolve_real(str(long_dir))

        junc = tmp_path / "junc_dir"
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junc), str(long_dir)],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            assert validate_workspace_root(str(junc), cfg_dir) == resolve_real(
                str(long_dir)
            )
