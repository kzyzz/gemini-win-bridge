"""Tests for C-02: workspace-keyed claims, leases, task visibility, and idle cleanup."""

from __future__ import annotations

import json
import time
from pathlib import Path

import anyio
from starlette.applications import Starlette
from starlette.testclient import TestClient

from gwb.auth.owner import hash_token
from gwb.commands.tasks import Task
from gwb.config import Config
from gwb.context import make_context
from gwb.files.paths import resolve_real
from gwb.tools.dispatcher import Dispatcher, HANDLERS
from gwb.web.pages import web_routes


def test_claim_survives_session_rotation_same_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "note.txt"
    cfg = Config(workspace=[str(ws)])
    assert cfg.session_claims == "workspace"
    ctx = make_context(cfg)
    disp = Dispatcher(ctx, HANDLERS)

    async def _run() -> None:
        _, err1 = await disp.call(
            "write_file", {"Path": str(target), "Content": "v1"}, session_id="S1"
        )
        assert not err1
        # Different transport session ID, same workspace: should succeed
        blocks2, err2 = await disp.call(
            "write_file",
            {"Path": str(target), "Content": "v2", "Overwrite": True},
            session_id="S2",
        )
        assert not err2, blocks2

    anyio.run(_run)
    assert target.read_text(encoding="utf-8") == "v2"


def test_claim_conflict_across_workspaces_still_rejected(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    sub = parent / "sub"
    sub.mkdir(parents=True)
    target = sub / "shared.txt"
    # Two separate workspace roots where `sub` is inside `parent`
    cfg = Config(workspace=[str(parent), str(sub)], session_claims="workspace")
    ctx = make_context(cfg)
    # Force parent to claim `target` via parent workspace root
    ctx.sessions.workspace_claims.claim(str(parent), str(target), "S1")

    disp = Dispatcher(ctx, HANDLERS)

    async def _run() -> None:
        blocks, err = await disp.call(
            "write_file", {"Path": str(target), "Content": "conflict"}, session_id="S2"
        )
        assert err
        msg = blocks[0]["text"]
        assert "Claim conflict" in msg
        assert resolve_real(str(parent)) in msg
        assert resolve_real(str(target)) in msg

    anyio.run(_run)


def test_claim_lease_expires(tmp_path: Path) -> None:
    ws1 = tmp_path / "ws1"
    ws2 = ws1 / "ws2"
    ws2.mkdir(parents=True)
    target = ws2 / "file.txt"

    cfg = Config(workspace=[str(ws1), str(ws2)], claim_lease_s=60)
    ctx = make_context(cfg)
    t0 = time.time() - 120
    ctx.sessions.workspace_claims.claim(str(ws1), str(target), "S1", now=t0)

    # Expired claim should no longer conflict
    assert ctx.sessions.workspace_claims.conflict_for(str(ws2), str(target)) is None
    assert ctx.sessions.workspace_claims.list_active() == []


def test_tasks_listable_by_new_session_same_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = Config(workspace=[str(ws)], session_claims="workspace")
    ctx = make_context(cfg)
    disp = Dispatcher(ctx, HANDLERS)

    # Register a task under S1 and also in workspace_tasks
    s1 = ctx.sessions.get("S1")
    task = Task(
        id="task-abc",
        session_id="S1",
        command="echo hi",
        daemon=False,
        summary="say hi",
        started=time.time(),
        proc=None,  # type: ignore[arg-type]
        status="running",
    )
    s1.tasks._tasks[task.id] = task
    ctx.sessions.tasks_for_workspace(str(ws))._tasks[task.id] = task

    async def _run() -> None:
        blocks, err = await disp.call("manage_task", {"Action": "list"}, session_id="S2")
        assert not err
        items = json.loads(blocks[0]["text"])
        assert any(item["taskId"] == "task-abc" for item in items)

    anyio.run(_run)


def test_session_idle_cleanup_keeps_workspace_state(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "keep.txt"
    cfg = Config(workspace=[str(ws)], session_claims="workspace")
    ctx = make_context(cfg)
    s1 = ctx.sessions.get("S1")
    s1.last_active = 100.0
    ctx.sessions.workspace_claims.claim(str(ws), str(target), "S1", now=time.time())
    task = Task(
        id="task-keep",
        session_id="S1",
        command="echo keep",
        daemon=False,
        summary="keep",
        started=time.time(),
        proc=None,  # type: ignore[arg-type]
        status="exited",
    )
    ctx.sessions.tasks_for_workspace(str(ws))._tasks[task.id] = task

    removed = ctx.sessions.cleanup(now=100.0 + ctx.sessions.idle_s + 10)
    assert removed == 1
    assert not ctx.sessions.has("S1")
    assert len(ctx.sessions.workspace_claims.list_active()) == 1
    assert ctx.sessions.tasks_for_workspace(str(ws)).get("task-keep") is not None


def test_strict_and_off_modes_preserved(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "strict.txt"

    cfg_strict = Config(workspace=[str(ws)], session_claims="strict")
    ctx_strict = make_context(cfg_strict)
    disp_strict = Dispatcher(ctx_strict, HANDLERS)

    async def _run_strict() -> None:
        _, err1 = await disp_strict.call(
            "write_file", {"Path": str(target), "Content": "a"}, session_id="S1"
        )
        assert not err1
        _, err2 = await disp_strict.call(
            "write_file",
            {"Path": str(target), "Content": "b", "Overwrite": True},
            session_id="S2",
        )
        assert err2

    anyio.run(_run_strict)

    cfg_off = Config(workspace=[str(ws)], session_claims="off")
    ctx_off = make_context(cfg_off)
    disp_off = Dispatcher(ctx_off, HANDLERS)

    async def _run_off() -> None:
        _, err1 = await disp_off.call(
            "write_file", {"Path": str(target), "Content": "c", "Overwrite": True}, session_id="S1"
        )
        assert not err1
        _, err2 = await disp_off.call(
            "write_file", {"Path": str(target), "Content": "d", "Overwrite": True}, session_id="S2"
        )
        assert not err2

    anyio.run(_run_off)


def test_web_displays_and_releases_workspace_claims(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "claimed.txt"
    cfg = Config(workspace=[str(ws)])
    ctx = make_context(cfg)
    ctx.sessions.workspace_claims.claim(str(ws), str(target), "S1")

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
    assert resolve_real(str(target)) in home.text

    # Extract csrf token
    import re

    m = re.search(r'name="csrf_token" value="([^"]+)"', home.text)
    assert m
    csrf = m.group(1)
    rel = client.post(
        "/web/claims/release",
        data={
            "workspace": resolve_real(str(ws)),
            "path": resolve_real(str(target)),
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert rel.status_code == 303
    assert ctx.sessions.workspace_claims.list_active() == []
