"""Tests for B-06: /mcp/readonly endpoint and OAuth server:read scope isolation."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from gwb.auth.provider import READONLY_SCOPE, SCOPE, BridgeProvider
from gwb.config import Config
from gwb.context import make_context
from gwb.server.app import READONLY_TOOLS, build_server, list_tools
from gwb.server.http_app import build_http_app


@pytest.mark.anyio
async def test_readonly_server_exposes_exact_subset_and_blocks_writes(ws):
    cfg = Config(workspace=[str(ws)])
    ctx = make_context(cfg)
    ro_server, ro_disp = build_server(ctx, readonly=True)

    listed = await list_tools(READONLY_TOOLS)
    assert {t.name for t in listed.tools} == set(READONLY_TOOLS)
    assert set(ro_disp.tool_names()) == set(READONLY_TOOLS)

    # Calling write_file / run_command / execute on readonly dispatcher fails.
    for tool_name in ("write_file", "edit_file", "run_command", "execute"):
        blocks, err = await ro_disp.call(tool_name, {})
        assert err is True

    # server_info on readonly dispatcher reports readonly: true.
    blocks, err = await ro_disp.call("server_info", {})
    assert not err
    info = json.loads(blocks[0]["text"])
    assert info["readonly"] is True
    assert info["local_url"].endswith("/mcp/readonly")

    # Full server_info does not report readonly: true.
    _, full_disp = build_server(ctx, readonly=False)
    blocks_full, err_full = await full_disp.call("server_info", {})
    assert not err_full
    info_full = json.loads(blocks_full[0]["text"])
    assert "readonly" not in info_full


def test_oauth_readonly_scope_isolated_from_full_mcp(ws, tmp_path):
    cfg = Config(workspace=[str(ws)], connect="public", public_base_url="https://x.example")
    ctx = make_context(cfg)
    provider = BridgeProvider(tmp_path / "clients.json", tokens_path=tmp_path / "tokens.dat")
    provider.set_issuer("https://x.example")
    app = build_http_app(
        ctx,
        cfg,
        issuer_url="https://x.example",
        provider=provider,
        hostnames=["x.example"],
    )

    ro_pair = provider._issue_pair("c1", [READONLY_SCOPE], "https://x.example/mcp/readonly")
    full_pair = provider._issue_pair("c1", [SCOPE], "https://x.example/mcp")

    with TestClient(app, base_url="https://x.example") as client:
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        }
        # Readonly token calling /mcp -> 403 insufficient_scope.
        r_denied = client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {ro_pair.access_token}",
                "Accept": "application/json, text/event-stream",
            },
            json=init_payload,
        )
        assert r_denied.status_code == 403

        # Readonly token calling /mcp/readonly -> 200.
        r_ro = client.post(
            "/mcp/readonly",
            headers={
                "Authorization": f"Bearer {ro_pair.access_token}",
                "Accept": "application/json, text/event-stream",
            },
            json=init_payload,
        )
        assert r_ro.status_code == 200

        # Full token calling /mcp/readonly -> 200 (downward compatible).
        r_full_ro = client.post(
            "/mcp/readonly",
            headers={
                "Authorization": f"Bearer {full_pair.access_token}",
                "Accept": "application/json, text/event-stream",
            },
            json=init_payload,
        )
        assert r_full_ro.status_code == 200

        # Protected resource metadata for /mcp/readonly advertises server:read.
        meta = client.get("/.well-known/oauth-protected-resource/mcp/readonly")
        assert meta.status_code == 200
        assert meta.json()["scopes_supported"] == [READONLY_SCOPE]
