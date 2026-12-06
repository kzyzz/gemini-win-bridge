"""Owner web console tests (Task 25): login cookie, throttle, CSRF, flows.

Most scenarios drive the routes with Starlette's ``TestClient`` — the
sync harness the brief prescribes, cookie jar and client address
included.  The one exception is the kill scenario: it starts a *real*
subprocess via ``runner.start``, and that subprocess transport — the
drain's ``proc.wait()`` future and every await inside
``terminate_tree`` — belongs to the loop that spawned it.
``TestClient`` runs the app through an anyio portal on a *different*
loop, where awaiting those futures raises ``RuntimeError``.  The kill
scenario therefore drives the same app with ``httpx2.ASGITransport``
inside the test's own event loop (the pattern of test_http_app.py) —
which is also how uvicorn serves these routes in production, where the
tools and the console share one loop.
"""

from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

import httpx2

from gwb.auth.owner import hash_token
from gwb.commands.runner import find_git_bash, start
from gwb.commands.runner import wait as wait_task
from gwb.commands.terminate import terminate_tree
from gwb.config import Config
from gwb.context import make_context
from gwb.i18n import MESSAGES, t
from gwb.web.cookies import (
    CSRF_COOKIE,
    OWNER_COOKIE,
    OWNER_MAX_AGE,
    cookie_header,
    make_csrf_token,
    make_owner_cookie,
    new_csrf_secret,
    verify_csrf_token,
    verify_owner_cookie,
)
from gwb.web.pages import web_routes
from gwb.web.throttle import LoginThrottle

_PASSWORD = "s3cret"
_OWNER_HASH = hash_token(_PASSWORD)

#: The security header set every /web response must carry (§5.9).
_SECURITY_HEADERS = {
    "cache-control": "no-store",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'",
}


def _console(
    ws,
    tmp_path,
    monkeypatch,
    *,
    connect="local",
    owner_hash=_OWNER_HASH,
    **route_kw,
):
    """The /web routes as their own Starlette app, plus the live context."""
    monkeypatch.setenv("GWB_CONFIG_DIR", str(tmp_path / "cfg"))
    cfg = Config(connect=connect, workspace=[str(ws)], language="en")
    ctx = make_context(cfg)
    app = Starlette(
        routes=web_routes(ctx, cfg, owner_hash=owner_hash, **route_kw)
    )
    return app, ctx, cfg


def _logged_in(app, password=_PASSWORD):
    """A TestClient that has completed the login handshake."""
    client = TestClient(app)
    response = client.post(
        "/web/login", data={"password": password}, follow_redirects=False
    )
    assert response.status_code == 303
    return client


# --- the login gate --------------------------------------------------------------


def test_get_web_redirects_to_login_when_not_logged_in(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = TestClient(app)
    response = client.get("/web", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/web/login?next=/web"


def test_login_next_accepts_only_relative_web_paths(ws, tmp_path, monkeypatch):
    """An absolute ``next`` collapses to ``/web`` (open-redirect guard)."""
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = TestClient(app)
    response = client.get("/web/login", params={"next": "https://evil.example"})
    assert response.status_code == 200
    assert 'name="next" value="/web"' in response.text
    # A real /web path survives; posting it lands there after login.
    client2 = TestClient(app)
    response = client2.post(
        "/web/login",
        data={"password": _PASSWORD, "next": "https://evil.example"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/web"


def test_wrong_password_401_then_sixth_attempt_429(ws, tmp_path, monkeypatch):
    """Five failures lock the client address; another address is unaffected."""
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = TestClient(app)
    for _ in range(5):
        response = client.post(
            "/web/login", data={"password": "wrong"}, follow_redirects=False
        )
        assert response.status_code == 401
        # The bad-password message is on the page (key hook and text).
        assert "web.login_bad" in response.text
        assert "Wrong password" in response.text
    sixth = client.post(
        "/web/login", data={"password": "wrong"}, follow_redirects=False
    )
    assert sixth.status_code == 429
    assert "throttled" in sixth.text
    # While locked the page view shows the countdown and no form at all.
    page = client.get("/web/login")
    assert page.status_code == 200
    assert "web.login_throttled" in page.text
    assert "s left" in page.text
    assert 'type="password"' not in page.text
    # A different client address never entered the lockout.
    other = TestClient(app, client=("9.9.9.9", 1))
    response = other.post(
        "/web/login", data={"password": "wrong"}, follow_redirects=False
    )
    assert response.status_code == 401


def test_login_success_sets_cookies_and_home_renders(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = TestClient(app)
    response = client.post(
        "/web/login", data={"password": _PASSWORD}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/web"
    set_cookies = response.headers.get_list("set-cookie")
    owner = next(s for s in set_cookies if s.startswith(f"{OWNER_COOKIE}="))
    assert "HttpOnly" in owner
    assert "SameSite=Strict" in owner
    assert f"Max-Age={OWNER_MAX_AGE}" in owner
    assert next(s for s in set_cookies if s.startswith(f"{CSRF_COOKIE}="))
    # The cookie jar carries the session: /web opens.
    page = client.get("/web")
    assert page.status_code == 200
    assert f"<title>{t('web.title', 'en')}</title>" in page.text
    assert f"<h1>{t('web.title', 'en')}</h1>" in page.text


def test_home_carries_the_security_headers(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = _logged_in(app)
    response = client.get("/web")
    for header, value in _SECURITY_HEADERS.items():
        assert response.headers[header] == value


# --- cookie and CSRF token primitives --------------------------------------------


def test_owner_cookie_roundtrip_and_failures():
    cookie = make_owner_cookie(_OWNER_HASH, now=1000.0)
    assert verify_owner_cookie(cookie, _OWNER_HASH, now=1000.0)
    # A different owner hash cannot validate it (rotating the password
    # invalidates every outstanding cookie).
    assert not verify_owner_cookie(cookie, hash_token("other"), now=1000.0)
    exp = float(cookie.split(".")[0])
    assert not verify_owner_cookie(cookie, _OWNER_HASH, now=exp + 1)
    assert verify_owner_cookie(cookie, _OWNER_HASH, now=exp - 1)
    # A tampered nonce breaks the constant-time signature check.
    parts = cookie.split(".")
    tampered = f"{parts[0]}.{'0' * len(parts[1])}.{parts[2]}"
    assert not verify_owner_cookie(tampered, _OWNER_HASH, now=1000.0)
    assert not verify_owner_cookie(None, _OWNER_HASH)
    assert not verify_owner_cookie("1.2", _OWNER_HASH)  # not three parts


def test_csrf_token_roundtrip_and_failures():
    secret = new_csrf_secret()
    token = make_csrf_token(secret)
    assert verify_csrf_token(token, secret)
    assert not verify_csrf_token(token, b"x" * 32)
    assert not verify_csrf_token(token + "x", secret)
    assert not verify_csrf_token(None, secret)
    assert not verify_csrf_token("no-dot", secret)
    assert not verify_csrf_token("", secret)


def test_cookie_header_flags():
    header = cookie_header("gwb_owner", "v", 100, secure=True)
    assert header == (
        "gwb_owner=v; Path=/web; HttpOnly; SameSite=Strict; Max-Age=100; Secure"
    )
    plain = cookie_header("gwb_owner", "v", 100, secure=False)
    assert "Secure" not in plain
    deleted = cookie_header("gwb_owner", "v", 100, secure=False, delete=True)
    assert deleted == "gwb_owner=; Path=/web; HttpOnly; SameSite=Strict; Max-Age=0"


# --- the throttle ------------------------------------------------------------------


def test_throttle_locks_after_max_fail_and_expires():
    throttle = LoginThrottle()
    for i in range(4):
        assert throttle.is_locked("k", now=100.0 + i) == 0
        throttle.record_failure("k", now=100.0 + i)
    assert throttle.is_locked("k", now=104.0) == 0
    throttle.record_failure("k", now=104.0)
    remaining = throttle.is_locked("k", now=104.5)
    assert 0 < remaining <= 60
    # Still locked a moment before the deadline, free at it.
    assert throttle.is_locked("k", now=163.9) > 0
    assert throttle.is_locked("k", now=164.0) == 0
    # After the lock served, the next failure starts a fresh window.
    throttle.record_failure("k", now=200.0)
    assert throttle._fails["k"] == (1, 200.0)


def test_throttle_window_expiry_and_reset():
    throttle = LoginThrottle()
    for i in range(4):
        throttle.record_failure("w", now=100.0 + i)
    # Outside the 60 s window the count starts over instead of locking.
    throttle.record_failure("w", now=161.0)
    assert throttle._fails["w"] == (1, 161.0)
    assert throttle.is_locked("w", now=161.5) == 0
    throttle.record_failure("w", now=161.5)
    throttle.reset("w")
    assert throttle.is_locked("w", now=162.0) == 0
    assert throttle._fails.get("w") is None


# --- CSRF on the state-changing routes ---------------------------------------------


def test_approve_requires_the_matching_csrf_token(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = _logged_in(app)
    token = client.cookies[CSRF_COOKIE]
    approval = ctx.approvals.create("S1", "rm -rf build", "deletes files")
    # No token at all: rejected before the store is touched.
    response = client.post(
        "/web/approve", data={"approval_id": approval.id}, follow_redirects=False
    )
    assert response.status_code == 403
    assert response.text == t("web.bad_csrf", "en")
    # A cookie but a different form value: just as rejected.
    response = client.post(
        "/web/approve",
        data={"approval_id": approval.id, "csrf_token": "forged"},
        follow_redirects=False,
    )
    assert response.status_code == 403
    assert ctx.approvals.pending()[0].id == approval.id
    # Matching token and cookie: through.
    response = client.post(
        "/web/approve",
        data={"approval_id": approval.id, "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/web"


def test_approve_flow_lists_escapes_and_consumes(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = _logged_in(app)
    approval = ctx.approvals.create("S1", "rm -rf build", "deletes files")
    page = client.get("/web")
    assert "rm -rf build" in page.text
    assert "deletes files" in page.text
    assert approval.id[:8] in page.text  # the row shows the id's first 8
    assert "/web/approve" in page.text and "/web/deny" in page.text
    assert '<input type="hidden" name="approval_id"' in page.text
    assert '<input type="hidden" name="csrf_token"' in page.text
    # Dangerous HTML in a command cannot reach the page unescaped.
    sneaky = ctx.approvals.create("S2", "echo <b>bold</b>", "r")
    page = client.get("/web")
    assert "&lt;b&gt;" in page.text
    assert "<b>bold</b>" not in page.text
    ctx.approvals.deny(sneaky.id)
    token = client.cookies[CSRF_COOKIE]
    response = client.post(
        "/web/approve",
        data={"approval_id": approval.id, "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert ctx.approvals.pending() == []
    consumed = ctx.approvals.consume("rm -rf build", "S1")
    assert consumed is not None and consumed.id == approval.id


def test_deny_flow_removes_without_consuming(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = _logged_in(app)
    approval = ctx.approvals.create("S1", "format c:", "wipes")
    response = client.post(
        "/web/deny",
        data={"approval_id": approval.id, "csrf_token": client.cookies[CSRF_COOKIE]},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert ctx.approvals.consume("format c:", "S1") is None
    # An unknown approval id answers 404, not a redirect.
    response = client.post(
        "/web/deny",
        data={"approval_id": "ffffffff", "csrf_token": client.cookies[CSRF_COOKIE]},
        follow_redirects=False,
    )
    assert response.status_code == 404


# --- the kill route ----------------------------------------------------------------


async def test_kill_unknown_id_404_and_running_task_dies(
    ws, tmp_path, monkeypatch
):
    if find_git_bash() is None:
        pytest.skip("Git Bash is not installed")
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    # Same-loop ASGI client: the subprocess transport, the drain and
    # terminate_tree all belong to this test's event loop (see the
    # module docstring for why TestClient cannot host this scenario).
    transport = httpx2.ASGITransport(app=app, client=("10.0.0.9", 4444))
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as hc:
        response = await hc.post("/web/login", data={"password": _PASSWORD})
        assert response.status_code == 303
        csrf = hc.cookies.get(CSRF_COOKIE)
        assert csrf
        # Unknown task id: plain 404 text.
        response = await hc.post(
            "/web/kill", data={"task_id": "t-000000", "csrf_token": csrf}
        )
        assert response.status_code == 404
        assert response.text == t("web.not_found", "en")

        task = await start(
            ctx.sessions.get("S1").tasks, "S1", "sleep 30", "git-bash", False, str(ws)
        )
        try:
            page = await hc.get("/web")
            assert task.id in page.text  # the running table lists it
            response = await hc.post(
                "/web/kill", data={"task_id": task.id, "csrf_token": csrf}
            )
            assert response.status_code == 303
            assert await wait_task(task, 10000)
            assert task.status == "killed"
        finally:
            # Belt and braces: no sleeper may outlive the test.
            if task.status == "running":
                task.killed = True
                await terminate_tree(task.proc, can_signal=False, job=task.job)
                await wait_task(task, 10000)


# --- no password configured --------------------------------------------------------


def test_without_password_every_page_is_the_notice(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch, owner_hash=None)
    client = TestClient(app)
    for path in ("/web", "/web/login"):
        response = client.get(path)
        assert response.status_code == 200
        assert "web.no_password_yet" in response.text
        assert "gwb password" in response.text
    response = client.get("/web/login")
    assert 'type="password"' not in response.text
    # And there is nothing to post a password to.
    response = client.post(
        "/web/login", data={"password": "x"}, follow_redirects=False
    )
    assert response.status_code == 403


# --- health, logout, cookie flags ----------------------------------------------------


def test_health_needs_no_auth_and_is_hermetic(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = TestClient(app)
    response = client.get("/web/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"


def test_logout_clears_both_cookies(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = _logged_in(app)
    response = client.post(
        "/web/logout", data={"csrf_token": client.cookies[CSRF_COOKIE]},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/web/login"
    cleared = response.headers.get_list("set-cookie")
    assert any(
        s.startswith(f"{OWNER_COOKIE}=;") and "Max-Age=0" in s for s in cleared
    )
    assert any(
        s.startswith(f"{CSRF_COOKIE}=;") and "Max-Age=0" in s for s in cleared
    )
    # The jar dropped both: the console demands a login again.
    response = client.get("/web", follow_redirects=False)
    assert response.status_code == 303


def test_remote_modes_mark_the_cookies_secure(ws, tmp_path, monkeypatch):
    for connect in ("tailscale", "cloudflare", "public"):
        app, ctx, cfg = _console(ws, tmp_path, monkeypatch, connect=connect)
        client = TestClient(app)
        response = client.post(
            "/web/login", data={"password": _PASSWORD}, follow_redirects=False
        )
        cookies = response.headers.get_list("set-cookie")
        assert cookies, connect
        for cookie in cookies:
            assert "Secure" in cookie, (connect, cookie)


def test_local_mode_omits_the_secure_flag(ws, tmp_path, monkeypatch):
    """Plain loopback serves http://, where Secure would drop the cookie."""
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch, connect="local")
    client = TestClient(app)
    response = client.post(
        "/web/login", data={"password": _PASSWORD}, follow_redirects=False
    )
    for cookie in response.headers.get_list("set-cookie"):
        assert "Secure" not in cookie


def test_web_routes_defaults_are_self_sufficient(ws, tmp_path, monkeypatch):
    """No csrf_secret / throttle given: the factory mints its own."""
    monkeypatch.setenv("GWB_CONFIG_DIR", str(tmp_path / "cfg"))
    cfg = Config(workspace=[str(ws)], language="en")
    ctx = make_context(cfg)
    app = Starlette(routes=web_routes(ctx, cfg, owner_hash=None))
    client = TestClient(app)
    assert client.get("/web/health").status_code == 200


# --- the i18n additions ---------------------------------------------------------------


def test_web_keys_exist_in_both_languages():
    keys = (
        "web.logout",
        "web.bad_csrf",
        "web.not_found",
        "web.command",
        "web.reason",
        "web.session_col",
        "web.tool_col",
        "web.status_col",
        "web.time_col",
        "web.no_pending",
        "web.no_running",
        "web.no_activity",
        "web.login_password",
        "web.remaining",
        "web.confirm_kill",
    )
    for lang in ("en", "zh"):
        for key in keys:
            assert key in MESSAGES[lang], (lang, key)
    assert t("web.remaining", "en", n=7) == "7 s left"
    assert "7" in t("web.remaining", "zh", n=7)


def test_home_renders_activity_and_empty_states(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = _logged_in(app)
    empty = client.get("/web")
    assert "web.no_pending" in empty.text
    assert "web.no_running" in empty.text
    assert "web.no_activity" in empty.text
    ctx.audit.add("S1", "read_file", {"Path": "x"}, True, "fine")
    ctx.audit.add("S1", "write_file", {"Path": "y"}, False, "boom")
    page = client.get("/web")
    assert "read_file" in page.text
    assert "write_file" in page.text
    assert "<td>ok</td>" in page.text
    assert "<td>ERR</td>" in page.text


def test_permission_mode_toggle_updates_live_context(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = _logged_in(app)
    csrf = client.cookies[CSRF_COOKIE]

    bad = client.post(
        "/web/permission",
        data={"permission_mode": "invalid", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert bad.status_code == 400

    res = client.post(
        "/web/permission",
        data={"permission_mode": "turbo", "confirm_turbo": "1", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert ctx.config.permission_mode == "turbo"
    page = client.get("/web")
    assert 'value="turbo" selected' in page.text


def test_workspace_hot_reload_from_web(ws, tmp_path, monkeypatch):
    app, ctx, cfg = _console(ws, tmp_path, monkeypatch)
    client = _logged_in(app)
    csrf = client.cookies[CSRF_COOKIE]

    extra = tmp_path / "extra_ws"
    extra.mkdir()
    target_file = extra / "hello.txt"
    target_file.write_text("hi", encoding="utf-8")

    # Initially outside workspace.
    with pytest.raises(Exception):
        ctx.guard.resolve_read(str(target_file))

    res = client.post(
        "/web/workspace",
        data={"action": "add", "path": str(extra), "csrf_token": csrf},
        follow_redirects=False,
    )
    assert res.status_code == 303
    from gwb.files.paths import resolve_real
    assert resolve_real(str(extra)) in ctx.config.workspace
    # Live PathGuard is hot-reloaded without restarting serve.
    assert ctx.guard.resolve_read(str(target_file))

    # Remove the added workspace root.
    res = client.post(
        "/web/workspace",
        data={"action": "remove", "path": str(extra.resolve()), "csrf_token": csrf},
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert str(extra.resolve()) not in ctx.config.workspace
    with pytest.raises(Exception):
        ctx.guard.resolve_read(str(target_file))
