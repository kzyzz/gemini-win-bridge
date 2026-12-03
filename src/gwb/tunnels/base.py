"""Tunnel primitives shared by every provider (design §5.11, W-10).

A tunnel is whatever puts a public HTTPS address in front of the
loopback server: Tailscale's Funnel, Cloudflare's quick tunnels, or a
reverse proxy the owner runs themselves (``public`` mode).  The
primitives here stay provider-agnostic — resolving the external tool,
running it once with captured output, and splitting a URL into its
hostname — so each provider module only contributes its own start and
stop story.
"""

from __future__ import annotations

import shutil
import subprocess
from typing import Protocol
from urllib.parse import urlsplit

from gwb.i18n import t

#: No console window flash for any external tool gwb spawns (W-10).
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class TunnelError(Exception):
    """A tunnel could not be started (or stopped asking a question).

    ``message`` is already translated text for the user; ``hint`` is
    the fix command (``winget install ...``, ``tailscale up``) or
    empty.  ``serve`` prints both and exits 1 — nothing is
    auto-installed, ever.
    """

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class Tunnel(Protocol):
    """The public side of a running serve.

    ``url`` is the public MCP endpoint (including ``/mcp``) — the one
    and only string the owner pastes into the Gemini connector.
    ``hostname`` is the DNS-rebinding allowlist entry (§2.7).
    ``stop`` tears the tunnel down; it never raises past the caller's
    shutdown handler.
    """

    url: str

    hostname: str

    def stop(self) -> None: ...


def resolve_binary(name: str) -> str | None:
    """Locate the external tool *name*; None when it is not installed.

    The returned absolute path is exactly what goes to ``subprocess``
    — on Windows it may be a ``.cmd``/``.exe``, and passing it directly
    (instead of the bare name) keeps ``subprocess`` from doing its own
    PATHEXT search again.
    """
    return shutil.which(name)


def run_tool(
    path: str, args: list[str], timeout: float = 30, *, lang: str = "en"
) -> subprocess.CompletedProcess:
    """Run the tool at *path* once, capturing output with no window.

    Output is decoded as UTF-8 with replacement so a tool writing its
    native code page cannot crash the server.  The whole call is
    bounded by *timeout*; a tool that never answers is reported as a
    :class:`TunnelError` instead of hanging serve forever.
    """
    try:
        return subprocess.run(
            [path, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise TunnelError(t("serve.tunnel_timeout", lang)) from exc
    except OSError as exc:
        # The binary vanished between the which() probe and the run —
        # the same user-facing outcome as a missing tool.
        raise TunnelError(f"{path}: {exc}") from exc


def hostname_of(url: str) -> str:
    """The host part of *url*, empty when there is none to parse."""
    return urlsplit(url).hostname or ""
