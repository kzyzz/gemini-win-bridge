"""Tests for B-07: session confinement (open / write_fence / full_jail) & sessionClaims."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from gwb.auth.owner import save_owner_token
from gwb.config import Config
from gwb.context import make_context
from gwb.files.paths import resolve_real
from gwb.server.app import build_server
from gwb.tools.command_tools import _cwd
from gwb.web.cookies import CSRF_COOKIE
from gwb.web.pages import web_routes
from starlette.applications import Starlette


@pytest.mark.anyio
async def test_confinement_full_jail_and_write_fence(ws):
    dir_a = ws / "proj_a"
    dir_b = ws / "proj_b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "a.txt").write_text("alpha", encoding="utf-8")
    (dir_b / "b.txt").write_text("beta", encoding="utf-8")

    cfg = Config(workspace=[str(ws)])
    ctx = make_context(cfg)
    _, disp = build_server(ctx)

    # First read binds proj_a as bound_root for S_jail.
    s_jail = ctx.sessions.get("S_jail")
    s_jail.confinement = "full_jail"
    blocks, err = await disp.call("read_file", {"Path": str(dir_a / "a.txt")}, session_id="S_jail")
    assert not err
    assert s_jail.bound_root == resolve_real(str(dir_a))

    # Reading outside bound_root under full_jail is rejected.
    blocks, err = await disp.call("read_file", {"Path": str(dir_b / "b.txt")}, session_id="S_jail")
    assert err
    assert "full_jail" in blocks[0]["text"]

    # Writing outside bound_root under full_jail is rejected.
    blocks, err = await disp.call(
        "write_file",
        {"Path": str(dir_b / "out.txt"), "Content": "x"},
        session_id="S_jail",
    )
    assert err

    # write_fence: reads outside bound_root are allowed; writes outside are rejected.
    s_fence = ctx.sessions.get("S_fence")
    s_fence.confinement = "write_fence"
    s_fence.bound_root = resolve_real(str(dir_a))
    blocks, err = await disp.call("read_file", {"Path": str(dir_b / "b.txt")}, session_id="S_fence")
    assert not err
    blocks, err = await disp.call(
        "write_file",
        {"Path": str(dir_b / "out.txt"), "Content": "x"},
        session_id="S_fence",
    )
    assert err
    assert "write_fence" in blocks[0]["text"]

    # _cwd under write_fence uses bound_root.
    from gwb.runtime.session import bind_session, reset_session
    tok = bind_session("S_fence")
    try:
        assert _cwd(ctx) == resolve_real(str(dir_a))
    finally:
        reset_session(tok)


@pytest.mark.anyio
async def test_session_claims_off_allows_rotating_sessions(ws):
    target = ws / "shared.txt"
    cfg = Config(workspace=[str(ws)], session_claims="off")
    ctx = make_context(cfg)
    _, disp = build_server(ctx)

    _, err1 = await disp.call(
        "write_file", {"Path": str(target), "Content": "v1"}, session_id="S1"
    )
    assert not err1
    _, err2 = await disp.call(
        "write_file",
        {"Path": str(target), "Content": "v2", "Overwrite": True},
        session_id="S2",
    )
    assert not err2
    assert target.read_text(encoding="utf-8") == "v2"


def test_web_session_confinement_switch_and_audit(ws, tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("GWB_CONFIG_DIR", str(cfg_dir))
    save_owner_token(cfg_dir, "pw")
    cfg = Config(workspace=[str(ws)])
    ctx = make_context(cfg)
    proj = ws / "proj"
    proj.mkdir()
    ctx.sessions.get("S1")

    from gwb.auth.owner import load_owner_hash
    app = Starlette(
        routes=web_routes(
            ctx, cfg, owner_hash=load_owner_hash(cfg_dir), csrf_secret=b"k" * 32
        )
    )
    client = TestClient(app)
    client.post("/web/login", data={"password": "pw", "next": "/web"})
    csrf = client.cookies[CSRF_COOKIE]

    res = client.post(
        "/web/session",
        data={
            "session_id": "S1",
            "confinement": "write_fence",
            "bound_root": str(proj),
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert ctx.sessions.get("S1").confinement == "write_fence"
    assert ctx.sessions.get("S1").bound_root == resolve_real(str(proj))
    assert any(e["tool"] == "session_confinement" for e in ctx.audit.recent(10))
