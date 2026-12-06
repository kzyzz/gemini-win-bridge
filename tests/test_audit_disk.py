"""Tests for C-01: persistent disk audit logging, rotation, retention, and /web/audit."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from starlette.applications import Starlette
from starlette.testclient import TestClient

from gwb.auth.owner import hash_token
from gwb.config import Config
from gwb.context import make_context
from gwb.runtime.audit import AuditLog
from gwb.server.http_app import build_http_app
from gwb.web.pages import web_routes


def test_audit_persists_to_disk(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit"
    log = AuditLog(50, audit_dir=audit_dir)
    log.add(
        "sess-1",
        "write_file",
        {"Path": r"D:\Projects\a.txt", "Content": "secret-body-should-not-appear"},
        True,
        "written",
        workspace=r"D:\Projects",
    )

    files = list(audit_dir.glob("audit-*.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["session"] == "sess-1"
    assert entry["tool"] == "write_file"
    assert entry["event"] == "tool_call"
    assert entry["workspace"] == r"D:\Projects"
    assert "logical_session" in entry
    assert "secret-body-should-not-appear" not in entry["args"]

    # Reload via a fresh AuditLog instance (simulating serve restart)
    reloaded = AuditLog(50, audit_dir=audit_dir)
    entries = reloaded.query_disk()
    assert len(entries) == 1
    assert entries[0]["tool"] == "write_file"


def test_audit_records_initialize_event(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = Config(workspace=[str(ws)])
    ctx = make_context(cfg)
    app = build_http_app(ctx, cfg)

    with TestClient(app, base_url="http://127.0.0.1:7676") as client:
        resp = client.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "gemini-test", "version": "1.0"},
                },
            },
        )
        assert resp.status_code == 200

    init_entries = [e for e in ctx.audit.recent(50) if e.get("event") == "initialize"]
    assert len(init_entries) == 1
    assert init_entries[0]["tool"] == "initialize"
    assert init_entries[0]["ok"] is True
    assert "gemini-test" in init_entries[0]["args"]

    disk_entries = ctx.audit.query_disk()
    assert any(e.get("event") == "initialize" for e in disk_entries)


def test_audit_write_failure_degrades_gracefully(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit"
    log = AuditLog(50, audit_dir=audit_dir)
    with patch.object(Path, "open", side_effect=OSError("disk full")):
        log.add("s1", "read_files", {"Paths": ["a.txt"]}, True, "ok")

    assert log.persist_error is not None
    assert "disk full" in log.persist_error
    recent = log.recent(10)
    assert len(recent) == 1
    assert recent[0]["tool"] == "read_files"


def test_audit_rotation_and_retention(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir(parents=True)
    old_day = (datetime.now() - timedelta(days=20)).strftime("%Y%m%d")
    keep_day = (datetime.now() - timedelta(days=2)).strftime("%Y%m%d")
    old_file = audit_dir / f"audit-{old_day}.jsonl"
    keep_file = audit_dir / f"audit-{keep_day}.jsonl"
    old_file.write_text('{"ts": 1, "tool": "old"}\n', encoding="utf-8")
    keep_file.write_text('{"ts": 2, "tool": "keep"}\n', encoding="utf-8")

    # Small max_file_bytes to trigger rotation
    log = AuditLog(50, audit_dir=audit_dir, retention_days=14, max_file_bytes=1024)
    assert not old_file.exists()
    assert keep_file.exists()

    for i in range(10):
        log.add(f"s-{i}", "list_dir", {"Path": r"D:\Projects"}, True, "x" * 200)

    today = datetime.now().strftime("%Y%m%d")
    today_files = sorted(audit_dir.glob(f"audit-{today}*.jsonl"))
    assert len(today_files) >= 2


def test_web_audit_endpoint_and_persist_banner(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = Config(workspace=[str(ws)])
    ctx = make_context(cfg)
    ctx.audit.add("s1", "project_summary", {"Path": str(ws)}, True, "ok", workspace=str(ws))
    ctx.audit.persist_error = "simulated write error"

    pw_hash = hash_token("pass1234")
    app = Starlette(routes=web_routes(ctx, cfg, owner_hash=pw_hash))
    client = TestClient(app)
    r = client.post(
        "/web/login",
        data={"password": "pass1234", "next": "/web"},
        follow_redirects=False,
    )
    assert r.status_code == 303

    home = client.get("/web")
    assert home.status_code == 200
    assert "simulated write error" in home.text
    assert "/web/audit" in home.text

    today = time.strftime("%Y-%m-%d", time.localtime())
    audit_page = client.get(f"/web/audit?date={today}")
    assert audit_page.status_code == 200
    assert "project_summary" in audit_page.text
