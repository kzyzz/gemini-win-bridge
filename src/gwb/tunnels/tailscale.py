"""The Tailscale Funnel tunnel (design §5.11, W-10).

The funnel is run by the machine's ``tailscaled``, not by gwb: the
only child here is the short-lived CLI call that opens it, so there is
nothing to babysit — but also nothing that dies with serve.  Stopping
therefore means asking the daemon to close the funnel (``funnel
off``), and a serve that was hard-killed leaves the funnel open, which
is exactly why :func:`start_tailscale` closes a stale one before
re-opening, and why ``gwb stop`` runs the same teardown as a fallback
(:func:`gwb.tunnels.manager.funnel_off_for`).
"""

from __future__ import annotations

import asyncio
import json
import logging

from gwb.i18n import t
from gwb.tunnels.base import TunnelError, resolve_binary, run_tool

#: Fix hint when the binary is missing; gwb never installs it itself.
FUNNEL_HINT = "winget install Tailscale.Tailscale"

#: Fix hint when the daemon is down or logged out.
_UP_HINT = "tailscale up"

#: Fix hint when ``funnel --bg --yes`` fails: either check the daemon
#: state, or enable Funnel plus HTTPS certificates in the admin console.
_FUNNEL_HINT = "tailscale funnel status / 在管理后台开启 Funnel 与 HTTPS 证书"

#: Trailing stderr lines that go into the funnel failure message.
_STDERR_TAIL = 3

#: Seconds a single tailscale CLI call may take (funnel up is the slow one).
_STATUS_TIMEOUT_S = 30.0
_FUNNEL_TIMEOUT_S = 60.0


def dns_name(path: str, *, lang: str = "en") -> str:
    """This machine's tailnet DNS name, trailing dot stripped.

    ``tailscale status --json`` answers even when the daemon is merely
    logged out, so every way it can refuse — non-zero exit, output that
    is not the expected JSON, no ``Self.DNSName`` — is reported as the
    same "not ready" error with the ``tailscale up`` hint.
    """
    not_ready = TunnelError(t("serve.tailscale_not_ready", lang), hint=_UP_HINT)
    proc = run_tool(path, ["status", "--json"], _STATUS_TIMEOUT_S, lang=lang)
    if proc.returncode != 0:
        raise not_ready
    try:
        name = json.loads(proc.stdout or "")["Self"]["DNSName"]
    except (json.JSONDecodeError, KeyError, TypeError):
        raise not_ready from None
    if not isinstance(name, str) or not name:
        raise not_ready
    return name.rstrip(".")


def funnel_off(path: str) -> None:
    """Close the funnel; every failure is debug-logged only.

    Teardown is best-effort by design: a funnel that refuses to close
    must not abort a shutdown, and the next serve re-closes it anyway.
    """
    log = logging.getLogger(__name__)
    try:
        proc = run_tool(path, ["funnel", "off"], timeout=15)
    except TunnelError:
        log.debug("tailscale funnel off timed out", exc_info=True)
        return
    if proc.returncode != 0:
        log.debug(
            "tailscale funnel off failed rc=%s: %s",
            proc.returncode,
            (proc.stderr or "").strip(),
        )


class TailscaleTunnel:
    """The funnel the daemon is holding open for this serve."""

    def __init__(self, path: str, hostname: str) -> None:
        self.url = f"https://{hostname}/mcp"
        self.hostname = hostname
        self._path = path

    def stop(self) -> None:
        """Close the funnel — the address stops answering right after."""
        funnel_off(self._path)


async def start_tailscale(port: int, *, lang: str = "en") -> TailscaleTunnel:
    """Open the funnel for *port*; the tunnel's URL is the DNS name.

    Every step blocks on a short ``subprocess.run`` answer from the
    daemon, so the whole sequence runs on a worker thread and never
    blocks the event loop that is about to serve.
    """
    return await asyncio.to_thread(_start_tailscale_sync, port, lang)


def _start_tailscale_sync(port: int, lang: str) -> TailscaleTunnel:
    """The blocking half of :func:`start_tailscale` (see its docstring)."""
    path = resolve_binary("tailscale")
    if path is None:
        raise TunnelError(t("doctor.tailscale_missing", lang), hint=FUNNEL_HINT)
    hostname = dns_name(path, lang=lang)
    # A stale funnel from a hard-killed serve still points 443 at the
    # old port; close it and re-open on the port this serve picked
    # (design §5.11 — never reuse the old funnel).
    funnel_off(path)
    proc = run_tool(
        path,
        ["funnel", "--bg", "--yes", str(port)],
        _FUNNEL_TIMEOUT_S,
        lang=lang,
    )
    if proc.returncode != 0:
        tail = "\n".join(
            (proc.stderr or "").strip().splitlines()[-_STDERR_TAIL:]
        )
        raise TunnelError(
            t("serve.funnel_failed", lang, detail=tail),
            hint=_FUNNEL_HINT,
        )
    return TailscaleTunnel(path, hostname)
