"""Safe entry points around the textual apps (Task 28).

Every failure of a textual app — a rendering exception, an unusable
terminal — is caught and degrades into the headless ``input()``
wizard or a plain subcommand hint.  The TUI must never crash the
process silently.
"""

from __future__ import annotations

import asyncio
import sys

from gwb.config import Config, load_config
from gwb.i18n import t
from gwb.tui.headless import apply_result, headless_wizard

#: The init usage line, shared with the CLI's no-config hint.
_INIT_USAGE = (
    "usage: gwb init [--workspace DIR] ... "
    "[--connect local|tailscale|cloudflare|public] [--port N] "
    "[--language en|zh] [--shell git-bash|powershell|cmd] [--yes]"
)


def _lang() -> str:
    """The configured language, tolerating a broken config."""
    try:
        cfg = load_config()
    except Exception:
        cfg = None
    return (cfg or Config()).language


async def _run_textual(app) -> object | None:
    """Run *app* to completion; its ``exit(value)`` value, or None.

    textual 8.2.8: ``run_async`` returns the exit value directly.
    A Ctrl+C in the TUI counts as a cancel, not a crash.
    """
    try:
        return await app.run_async()
    except KeyboardInterrupt:
        return None


def _fallback_reason(e: BaseException) -> None:
    """Announce the TUI failure on stderr, in words and as a marker.

    The localized message is for the user; the ``tui.fallback`` key
    plus the plain ``type: message`` line stays greppable and ASCII.
    """
    reason = f"{type(e).__name__}: {e}"
    print(t("tui.fallback", _lang(), error=reason), file=sys.stderr)
    print(f"tui.fallback: {reason}", file=sys.stderr)


def run_setup(config_dir, current: dict | None = None) -> int:
    """``gwb init`` / ``gwb setup`` interactive flow; the exit code.

    Order of defense: non-TTY refuses up front; any textual failure
    falls back to headless; a cancel returns 1; a completed result is
    persisted with the owner password printed exactly once.
    """
    if not sys.stdin.isatty():
        print(t("cli.tty_only", _lang()), file=sys.stderr)
        print(_INIT_USAGE)
        return 1
    from gwb.tui.wizard import SetupWizard

    result = None
    try:
        result = asyncio.run(_run_textual(SetupWizard(prefill=current)))
    except Exception as e:  # textual internals, OSError, terminal quirks
        _fallback_reason(e)
    if result is None:
        result = headless_wizard(current)
    if result is None:  # cancelled / ^C / EOF
        return 1
    token = apply_result(result, config_dir)
    print(t("init.done", _lang(), path=str(config_dir / "config.json")))
    print(f"MCP URL: {_result_url(result)}")
    print(t("init.steps", _lang()))
    if token:
        print(t("init.password_once", _lang(), token=token))
    return 0


def run_main(cfg: Config, config_dir) -> int:
    """The main screen; a TUI failure prints the usable subcommands."""
    from gwb.tui.main import GwbMain

    try:
        asyncio.run(_run_textual(GwbMain(cfg, config_dir)))
        return 0
    except Exception as e:
        _fallback_reason(e)
        print(_INIT_USAGE)
        print("subcommands: init config doctor password url status stop serve stdio setup")
        return 1


def _result_url(result: dict) -> str:
    """The MCP URL line for a wizard result (same shapes as the preview)."""
    connect = result.get("connect", "local")
    port = result.get("listenPort", 7676)
    if connect == "local":
        return f"http://127.0.0.1:{port}/mcp"
    if connect == "public":
        return f"{(result.get('publicBaseUrl') or '').rstrip('/')}/mcp"
    if connect == "tailscale":
        return "https://<machine>.<tailnet>.ts.net/mcp (decided by tailscale at serve time)"
    return "https://<random>.trycloudflare.com/mcp (assigned on every serve start)"
