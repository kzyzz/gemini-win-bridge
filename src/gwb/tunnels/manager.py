"""The tunnel chooser: one connect mode, one start/stop story (§5.11).

``serve`` asks for "the public side of this configuration" and stays
ignorant of which external tool that means.  ``local`` has none, and
``public`` has none to start either — its URL is configured, so the
static stand-in only exists so the rest of serve can treat every
remote mode the same way.
"""

from __future__ import annotations

from gwb.config import Config
from gwb.tunnels.base import Tunnel, hostname_of, resolve_binary
from gwb.tunnels.cloudflare import start_cloudflare
from gwb.tunnels.tailscale import funnel_off, start_tailscale


class _StaticTunnel:
    """The ``public`` mode stand-in: the URL comes from config.json.

    The reverse proxy is the owner's; gwb starts nothing and stops
    nothing — ``stop()`` exists only so serve's cleanup never has to
    ask which kind of tunnel it is holding.
    """

    def __init__(self, url: str) -> None:
        self.url = url
        self.hostname = hostname_of(url)

    def stop(self) -> None:
        """Nothing runs here, so there is nothing to stop."""


async def start_tunnel(cfg: Config, port: int) -> Tunnel | None:
    """The public side of *cfg* in front of ``127.0.0.1:<port>``.

    Returns None for local mode (loopback is the whole story), a
    static URL for public mode, and the provider's real tunnel
    otherwise.  Raises :class:`~gwb.tunnels.base.TunnelError` — never
    a provider-specific exception — when the external tool is missing
    or refuses to come up.
    """
    if cfg.connect == "local":
        return None
    if cfg.connect == "public":
        base = (cfg.public_base_url or "").rstrip("/")
        return _StaticTunnel(f"{base}/mcp")
    if cfg.connect == "tailscale":
        return await start_tailscale(port, lang=cfg.language)
    return await start_cloudflare(port, lang=cfg.language)


def funnel_off_for(cfg: Config) -> None:
    """Close the funnel a tailscale serve left open (``gwb stop``).

    The safety net for a serve that was hard-killed: Windows never
    runs a killed process's cleanup, so the funnel survives pointing
    at a dead port until someone closes it (§5.10).  No tailscale on
    PATH — nothing this gwb could have opened — is a no-op, not an
    error.
    """
    if cfg.connect != "tailscale":
        return
    path = resolve_binary("tailscale")
    if path is not None:
        funnel_off(path)
