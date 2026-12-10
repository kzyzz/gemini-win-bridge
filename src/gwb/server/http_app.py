"""MCP Streamable HTTP application and the uvicorn lifecycle.

This is the local-mode wiring of Task 20's ``Server`` plus Task 26's
remote-mode OAuth: port selection (W-10), the ``/healthz`` probe, the
DNS-rebinding allowlist (loopback local mode leaves it to the SDK's
built-in protection, task brief §2.7's hostnames otherwise) and
:func:`serve_http` — uvicorn in a background thread so the main
thread stays the asyncio runner's, which is what lets a Ctrl+C arrive
as a task cancellation instead of a lost signal.

Remote modes (``provider`` + ``issuer_url``) assemble the SDK's
:class:`AuthSettings`: the authorization-server endpoints
(``/register``, ``/authorize``, ``/token``, ``/revoke`` and the
well-known metadata) mount alongside ``/mcp``, which then demands a
bearer token.  ``extra_routes`` carries the ``/web`` console and the
OAuth consent page that ``cli.cmd_serve`` passes in.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time
from typing import Callable

import uvicorn
from mcp.server.auth.middleware.auth_context import AuthContextMiddleware
from mcp.server.auth.middleware.bearer_auth import (
    AuthenticatedUser,
    RequireAuthMiddleware,
)
from mcp.server.auth.routes import (
    build_resource_metadata_url,
    create_protected_resource_routes,
)
from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)
from mcp.server.streamable_http_manager import (
    StreamableHTTPASGIApp,
    StreamableHTTPSessionManager,
)
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from gwb.auth.provider import READONLY_SCOPE, SCOPE
from gwb.auth.verifier import BridgeTokenVerifier
from gwb.config import Config, ConfigError
from gwb.constants import MAX_PORT_ATTEMPTS, SESSION_IDLE_S
from gwb.context import AppContext
from gwb.i18n import t
from gwb.server.app import build_server, version

#: Seconds :func:`serve_http` waits for uvicorn's ``started`` flag.
_START_TIMEOUT_S = 10.0
#: Poll interval while waiting for that flag.
_START_POLL_S = 0.05
#: Poll interval of the responsive join loop.
_JOIN_POLL_S = 0.2
#: Seconds a Ctrl+C shutdown gives uvicorn to exit on its own.
_SHUTDOWN_JOIN_S = 5.0


def pick_port(cfg: Config, attempts: int = MAX_PORT_ATTEMPTS) -> int:
    """The first bindable port from ``cfg.listen_port`` upward (W-10).

    Each candidate is bound on ``cfg.bind_host()`` and closed again;
    ``SO_EXCLUSIVEADDRUSE`` (Windows) keeps a port in TIME_WAIT from
    counting as free, so a restarting server never picks its own
    lingering socket.  All *attempts* busy raise :class:`ConfigError`.
    """
    host = cfg.bind_host()
    for port in range(cfg.listen_port, cfg.listen_port + attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                sock.bind((host, port))
            except OSError:
                continue
            return port
    raise ConfigError(
        t(
            "serve.all_ports_busy",
            cfg.language,
            start=cfg.listen_port,
            end=cfg.listen_port + attempts - 1,
        )
    )


def allowed_hosts_for(
    cfg: Config, hostnames: list[str]
) -> TransportSecuritySettings | None:
    """The DNS-rebinding settings for *cfg*, or None for plain loopback.

    A loopback bind without extra hostnames returns None, letting the
    SDK enable its own protection (``127.0.0.1``/``localhost``/``[::1]``
    with any port).  Anything else — a non-loopback bind or tunnel
    hostnames — gets the task brief §2.7 allowlist: every hostname both
    bare and with a wildcard port (a tunnel terminates TLS on 443, so
    the browser's Host header carries no port) plus the loopback
    hosts, every hostname's https origin plus the loopback origins and
    Gemini's.
    """
    if not hostnames and cfg.bind_host() in ("127.0.0.1", "localhost", "::1"):
        return None
    hosts = [
        entry
        for hostname in hostnames
        for entry in (hostname, f"{hostname}:*")
    ]
    origins = [f"https://{hostname}" for hostname in hostnames]
    return TransportSecuritySettings(
        allowed_hosts=hosts + ["127.0.0.1:*", "localhost:*"],
        allowed_origins=origins
        + [
            "http://127.0.0.1:*",
            "http://localhost:*",
            "https://gemini.google.com",
        ],
    )


def health_endpoint(ctx: AppContext) -> Callable:
    """The ``GET /healthz`` endpoint for *ctx*.

    ``ok``/``version``/``connect`` are always safe to show; the
    workspace roots only in local mode — a remote client must not learn
    where the owner's files live.
    """

    async def health(request: Request) -> JSONResponse:
        cfg = ctx.config
        return JSONResponse(
            {
                "ok": True,
                "version": version(),
                "connect": cfg.connect,
                "workspace": list(cfg.workspace) if cfg.connect == "local" else None,
            }
        )

    return health


class _RequireAnyScopeMiddleware(RequireAuthMiddleware):
    """Require at least one of *allowed_scopes* on the bearer token."""

    async def __call__(self, scope, receive, send) -> None:
        auth_user = scope.get("user")
        if not isinstance(auth_user, AuthenticatedUser):
            await self._send_auth_error(
                send,
                status_code=401,
                error="invalid_token",
                description="Authentication required",
            )
            return
        auth_credentials = scope.get("auth")
        token_scopes = set(auth_credentials.scopes) if auth_credentials else set()
        if not any(s in token_scopes for s in self.required_scopes):
            await self._send_auth_error(
                send,
                status_code=403,
                error="insufficient_scope",
                description=f"Required one of scopes: {', '.join(self.required_scopes)}",
            )
            return
        await self.app(scope, receive, send)


def build_http_app(
    ctx: AppContext,
    cfg: Config,
    *,
    issuer_url: str | None = None,
    token_verifier=None,
    provider=None,
    hostnames: list[str] | None = None,
    extra_routes: list | None = None,
) -> Starlette:
    """The Streamable HTTP Starlette app serving *ctx*'s tools.

    ``/healthz`` plus *extra_routes* (the ``/web`` console and the OAuth
    consent page) ride along as custom routes on the same app.

    Local mode passes neither ``provider`` nor ``issuer_url``: the SDK
    serves ``/mcp`` and ``/mcp/readonly`` unauthenticated.
    Remote modes pass both, and the full OAuth 2.1 authorization server
    mounts around ``/mcp`` (requiring ``gemini-win-bridge``) and
    ``/mcp/readonly`` (accepting ``server:read`` or ``gemini-win-bridge``).
    """
    server, _ = build_server(ctx)
    ro_server, _ = build_server(ctx, readonly=True)
    security = allowed_hosts_for(cfg, hostnames or [])
    ro_session_manager = StreamableHTTPSessionManager(
        app=ro_server,
        json_response=False,
        stateless=False,
        security_settings=security,
        session_idle_timeout=SESSION_IDLE_S,
    )
    ro_asgi = StreamableHTTPASGIApp(ro_session_manager)

    routes = [Route("/healthz", health_endpoint(ctx), methods=["GET"])]
    routes += extra_routes or []
    auth = None
    issuer = issuer_url.rstrip("/") if issuer_url else None
    if provider is not None and issuer:
        if token_verifier is None:
            token_verifier = BridgeTokenVerifier(provider)
        auth = AuthSettings(
            issuer_url=issuer,
            resource_server_url=f"{issuer}/mcp",
            required_scopes=[SCOPE],
            validate_token_resource=False,
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=[READONLY_SCOPE, SCOPE],
                default_scopes=[READONLY_SCOPE, SCOPE],
            ),
            # Without this the /revoke endpoint never mounts, and the
            # brief's revocation scenario would 404.
            revocation_options=RevocationOptions(enabled=True),
        )
    if token_verifier is not None:
        ro_meta = (
            build_resource_metadata_url(f"{issuer}/mcp/readonly")
            if issuer
            else None
        )
        routes.append(
            Route(
                "/mcp/readonly",
                endpoint=_RequireAnyScopeMiddleware(
                    ro_asgi, [READONLY_SCOPE, SCOPE], ro_meta
                ),
            )
        )
        if issuer:
            routes.extend(
                create_protected_resource_routes(
                    resource_url=f"{issuer}/mcp/readonly",
                    authorization_servers=[issuer],
                    scopes_supported=[READONLY_SCOPE],
                )
            )
    else:
        routes.append(Route("/mcp/readonly", endpoint=ro_asgi))

    app = server.streamable_http_app(
        host=cfg.bind_host(),
        transport_security=security,
        auth=auth,
        token_verifier=token_verifier,
        auth_server_provider=provider,
        custom_starlette_routes=routes,
        session_idle_timeout=SESSION_IDLE_S,
    )
    main_lifespan = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def _combined_lifespan(starlette_app):
        async with contextlib.AsyncExitStack() as stack:
            await stack.enter_async_context(main_lifespan(starlette_app))
            await stack.enter_async_context(ro_session_manager.run())
            yield

    app.router.lifespan_context = _combined_lifespan
    return app


async def serve_http(
    app: Starlette, cfg: Config, port: int, on_listening: Callable[[int], None]
) -> None:
    """Run uvicorn for *app* until Ctrl+C, on the main asyncio loop.

    ``server.run()`` (the sync wrapper around ``serve()``) runs in a
    background thread (uvicorn's signal capture no-ops off the main
    thread, so it never fights the CLI for the console); the main
    coroutine waits for the ``started`` flag with
    short awaits — a 10 s budget, ``RuntimeError`` past it — fires
    ``on_listening(port)``, then joins the thread through a poll loop
    instead of a blocking join.  That keeps the event loop schedulable,
    which is what makes the first Ctrl+C arrive as a task cancellation
    the asyncio runner can deliver; both it and a raw
    ``KeyboardInterrupt`` (second Ctrl+C) ask uvicorn to exit and give
    it a bounded ``join(5)``, so cleanup in the caller's ``finally``
    always runs.
    """
    config = uvicorn.Config(
        app, host=cfg.bind_host(), port=port, log_level="warning", access_log=False
    )
    server = uvicorn.Server(config)
    # server.run() is the sync wrapper around the serve() coroutine, and
    # uvicorn's auto loop factory gives Windows a Proactor loop — what
    # run_command's subprocess spawning needs.
    thread = threading.Thread(target=server.run, name="gwb-uvicorn", daemon=True)
    thread.start()
    # One guard around the whole lifetime — startup poll included — so
    # an interrupt at any await point still asks uvicorn to exit
    # instead of leaving a serving daemon thread behind.
    try:
        deadline = time.monotonic() + _START_TIMEOUT_S
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError(f"the server thread died before port {port} was up")
            if time.monotonic() > deadline:
                server.should_exit = True
                raise RuntimeError(
                    f"the server did not start within {int(_START_TIMEOUT_S)} s"
                )
            await asyncio.sleep(_START_POLL_S)
        on_listening(port)
        while thread.is_alive():
            await asyncio.sleep(_JOIN_POLL_S)
    except (asyncio.CancelledError, KeyboardInterrupt):
        # Ctrl+C: ask uvicorn to exit and give it a bounded join so the
        # caller's finally-block cleanup still happens.
        server.should_exit = True
        thread.join(_SHUTDOWN_JOIN_S)
