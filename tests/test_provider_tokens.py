"""Tests for DPAPI token persistence, versioning, and invalidation (B-03)."""

from __future__ import annotations

import json
import sys
import time

import pytest
from mcp.server.auth.provider import AccessToken
from mcp.shared.auth import OAuthClientInformationFull

from gwb import cli
from gwb.auth.dpapi import protect
from gwb.auth.provider import BridgeProvider, TOKENS_FORMAT_VERSION
from gwb.doctor import run_doctor


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows-only")


def _register(provider: BridgeProvider, cid: str = "client-1") -> OAuthClientInformationFull:
    info = OAuthClientInformationFull(
        client_id=cid,
        redirect_uris=["https://example.com/cb"],
        grant_types=["authorization_code", "refresh_token"],
        scope="gemini-win-bridge",
    )
    provider._clients[cid] = info
    provider.save_clients()
    return info


@pytest.mark.asyncio
async def test_tokens_roundtrip_and_version_field(tmp_path):
    clients_path = tmp_path / "clients.json"
    p1 = BridgeProvider(clients_path)
    _register(p1)
    pair = p1._issue_pair("client-1", ["gemini-win-bridge"], "https://example.com/mcp")
    assert p1.tokens_path is not None and p1.tokens_path.is_file()

    # Reload in a fresh provider instance (simulating server restart).
    p2 = BridgeProvider(clients_path)
    loaded_access = await p2.load_access_token(pair.access_token)
    assert loaded_access is not None
    assert loaded_access.client_id == "client-1"
    assert pair.refresh_token in p2._refresh


@pytest.mark.asyncio
async def test_expired_tokens_are_not_loaded(tmp_path):
    clients_path = tmp_path / "clients.json"
    p1 = BridgeProvider(clients_path)
    p1._access["expired-tok"] = AccessToken(
        token="expired-tok",
        client_id="client-1",
        scopes=["gemini-win-bridge"],
        expires_at=int(time.time()) - 10,
    )
    p1._refresh["expired-ref"] = ("client-1", ["gemini-win-bridge"], time.time() - 10)
    p1.save_tokens()

    p2 = BridgeProvider(clients_path)
    assert await p2.load_access_token("expired-tok") is None
    assert "expired-ref" not in p2._refresh


def test_corrupt_tokens_file_does_not_crash(tmp_path):
    clients_path = tmp_path / "clients.json"
    tokens_path = tmp_path / "tokens.dat"
    tokens_path.write_bytes(b"not-valid-dpapi-ciphertext")

    p = BridgeProvider(clients_path)
    assert p._access == {}
    assert p._refresh == {}


def test_unsupported_future_version_clears_tokens(tmp_path):
    clients_path = tmp_path / "clients.json"
    tokens_path = tmp_path / "tokens.dat"
    payload = json.dumps(
        {
            "v": TOKENS_FORMAT_VERSION + 1,
            "access": [
                {
                    "token": "future-tok",
                    "client_id": "c1",
                    "scopes": ["gemini-win-bridge"],
                    "expires_at": int(time.time()) + 3600,
                }
            ],
        }
    ).encode("utf-8")
    tokens_path.write_bytes(protect(payload))

    p = BridgeProvider(clients_path)
    assert p._access == {}
    assert p._refresh == {}


@pytest.mark.asyncio
async def test_password_rotation_invalidates_persisted_tokens(tmp_path, monkeypatch):
    monkeypatch.setenv("GWB_CONFIG_DIR", str(tmp_path))
    clients_path = tmp_path / "clients.json"
    p1 = BridgeProvider(clients_path)
    _register(p1)
    pair = p1._issue_pair("client-1", ["gemini-win-bridge"], None)
    assert (tmp_path / "tokens.dat").is_file()

    rc = cli.main(["password", "--set", "new-strong-password-123"])
    assert rc == 0
    assert not (tmp_path / "tokens.dat").exists()

    p2 = BridgeProvider(clients_path)
    assert await p2.load_access_token(pair.access_token) is None


@pytest.mark.asyncio
async def test_revoke_token_and_revoke_client_persist_invalidation(tmp_path):
    clients_path = tmp_path / "clients.json"
    p1 = BridgeProvider(clients_path)
    _register(p1, "c1")
    _register(p1, "c2")
    pair1 = p1._issue_pair("c1", ["gemini-win-bridge"], None)
    pair2 = p1._issue_pair("c2", ["gemini-win-bridge"], None)

    # Revoke single refresh token for c1.
    await p1.revoke_token(pair1.refresh_token)
    p2 = BridgeProvider(clients_path)
    assert await p2.load_access_token(pair1.access_token) is None
    assert await p2.load_access_token(pair2.access_token) is not None

    # Revoke entire client c2.
    assert p2.revoke_client("c2") is True
    p3 = BridgeProvider(clients_path)
    assert await p3.get_client("c2") is None
    assert await p3.load_access_token(pair2.access_token) is None


def test_doctor_includes_dpapi_check(tmp_path, monkeypatch):
    monkeypatch.setenv("GWB_CONFIG_DIR", str(tmp_path))
    checks = {c.name: c for c in run_doctor(None)}
    assert "dpapi" in checks
    assert checks["dpapi"].ok is True
