"""Tests for C-04 (logical session & migration) and C-06 (connection freshness & recovery)."""

from __future__ import annotations

import time
from pathlib import Path

import anyio
from starlette.applications import Starlette
from starlette.testclient import TestClient

from gwb.auth.owner import hash_token
from gwb.config import Config, config_dir
from gwb.constants import IDLE_STALE_WARN_S, INSTRUCTIONS_VERSION
from gwb.context import make_context
from gwb.doctor import run_doctor
from gwb.files.paths import resolve_real
from gwb.runtime.session import SessionStore
from gwb.tools.dispatcher import Dispatcher, HANDLERS
from gwb.web.pages import web_routes


def test_logical_key_stable_across_transport_sessions(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    f = ws / "a.txt"
    f.write_text("hello", encoding="utf-8")
    ctx = make_context(Config(workspace=[str(ws)]))
    disp = Dispatcher(ctx, HANDLERS)

    async def _run() -> None:
        _, e1 = await disp.call("read_file", {"Path": str(f)}, session_id="T1")
        assert not e1
        _, e2 = await disp.call("read_file", {"Path": str(f)}, session_id="T2")
        assert not e2

    anyio.run(_run)
    entries = [e for e in ctx.audit.recent(20) if e["tool"] == "read_file"]
    assert len(entries) == 2
    assert entries[0]["session"] == "T1"
    assert entries[1]["session"] == "T2"
    assert entries[0]["logical_session"] is not None
    assert entries[0]["logical_session"] == entries[1]["logical_session"]


def test_fence_restored_for_new_session_same_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    f = ws / "inside.txt"
    f.write_text("ok", encoding="utf-8")
    cfg = Config(workspace=[str(ws)])
    ctx1 = make_context(cfg)
    ctx1.sessions.set_workspace_fence(str(ws), "full_jail")

    # Simulate server restart with a fresh AppContext and a brand-new transport session
    ctx2 = make_context(cfg)
    disp2 = Dispatcher(ctx2, HANDLERS)

    async def _run() -> None:
        _, err = await disp2.call("read_file", {"Path": str(f)}, session_id="NEW_SID")
        assert not err

    anyio.run(_run)
    assert ctx2.sessions.get("NEW_SID").confinement == "full_jail"
    assert ctx2.sessions.get("NEW_SID").bound_root == resolve_real(str(ws))


def test_pending_approvals_listable_by_workspace(tmp_path: Path) -> None:
    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir()
    ws2.mkdir()
    ctx = make_context(Config(workspace=[str(ws1), str(ws2)]))
    lk1 = SessionStore.logical_key_for(str(ws1))
    lk2 = SessionStore.logical_key_for(str(ws2))
    ctx.approvals.create("S1", "cmd1", "reason1", workspace=resolve_real(str(ws1)), logical_session=lk1)
    ctx.approvals.create("S2", "cmd2", "reason2", workspace=resolve_real(str(ws2)), logical_session=lk2)

    p1 = ctx.approvals.pending(workspace=resolve_real(str(ws1)))
    assert len(p1) == 1
    assert p1[0].command == "cmd1"
    p_lk2 = ctx.approvals.pending(logical_session=lk2)
    assert len(p_lk2) == 1
    assert p_lk2[0].command == "cmd2"


def test_approval_does_not_leak_to_sibling_call(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = make_context(Config(workspace=[str(ws)], permission_mode="review"))
    disp = Dispatcher(ctx, HANDLERS)
    f1 = ws / "one.txt"
    f2 = ws / "two.txt"

    async def _run() -> None:
        _, err1 = await disp.call(
            "write_file", {"Path": str(f1), "Content": "1"}, session_id="S1"
        )
        assert err1
        pending = ctx.approvals.pending()
        assert len(pending) == 1
        ctx.approvals.approve(pending[0].id)

        # Sibling call on f2 with Confirm=true must NOT reuse f1's approval
        blocks_sib, err_sib = await disp.call(
            "write_file",
            {"Path": str(f2), "Content": "2", "Confirm": True},
            session_id="S2",
        )
        assert err_sib
        assert "No valid approval" in blocks_sib[0]["text"]

        # Exact retry on f1 succeeds (even from rotated session S2)
        _, err_ok = await disp.call(
            "write_file",
            {"Path": str(f1), "Content": "1", "Confirm": True},
            session_id="S2",
        )
        assert not err_ok

    anyio.run(_run)


def test_orphan_session_state_discarded_with_audit(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = make_context(Config(workspace=[str(ws)]))
    orphan = ctx.sessions.get("ORPHAN_1")
    orphan.claims.claim(str(tmp_path / "outside.txt"))
    orphan.confinement = "write_fence"

    discarded = ctx.sessions.migrate_legacy_sessions(ctx.guard, audit=ctx.audit)
    assert discarded == 1
    assert not orphan.claims.paths
    assert orphan.confinement == "open"
    assert any(e.get("event") == "session_migrate_orphan" for e in ctx.audit.recent(20))


def test_web_status_shows_last_initialize_and_call(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = Config(workspace=[str(ws)])
    ctx = make_context(cfg)
    ctx.audit.add("s1", "initialize", {}, True, "initialized", event="initialize")
    ctx.audit.add("s1", "read_files", {}, True, "ok", event="tool_call")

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
    assert "Connection Status" in home.text
    assert INSTRUCTIONS_VERSION in home.text
    assert "/web/recovery" in home.text

    rec = client.get("/web/recovery")
    assert rec.status_code == 200
    assert "read_file" in rec.text


def test_stale_connection_flag_after_idle_timeout(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = Config(workspace=[str(ws)])
    ctx = make_context(cfg)
    ctx.audit.add("s1", "read_files", {}, True, "ok", event="tool_call")
    # Backdate the entry beyond IDLE_STALE_WARN_S
    ctx.audit._entries[-1]["ts"] = time.time() - (IDLE_STALE_WARN_S + 120)

    pw_hash = hash_token("pass1234")
    app = Starlette(routes=web_routes(ctx, cfg, owner_hash=pw_hash))
    client = TestClient(app)
    client.post(
        "/web/login",
        data={"password": "pass1234", "next": "/web"},
        follow_redirects=False,
    )
    home = client.get("/web")
    assert home.status_code == 200
    assert "web.stale_connection" in home.text


def test_write_retry_after_reconnect_has_no_claim_conflict(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "retry.txt"
    ctx = make_context(Config(workspace=[str(ws)]))
    disp = Dispatcher(ctx, HANDLERS)

    async def _run() -> None:
        _, e1 = await disp.call(
            "write_file",
            {"Path": str(target), "Content": "v1", "Overwrite": True},
            session_id="CONN_1",
        )
        assert not e1
        # Simulate reconnect with new transport session retrying the same write
        b2, e2 = await disp.call(
            "write_file",
            {"Path": str(target), "Content": "v1", "Overwrite": True},
            session_id="CONN_2",
        )
        assert not e2, b2

    anyio.run(_run)


def test_doctor_includes_audit_activity_check(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = Config(workspace=[str(ws)])
    ctx = make_context(cfg)
    ctx.audit.add("s1", "initialize", {}, True, "initialized", event="initialize")

    checks = run_doctor(cfg)
    names = [c.name for c in checks]
    assert "audit_24h" in names
    audit_check = next(c for c in checks if c.name == "audit_24h")
    assert "init=1" in audit_check.detail
