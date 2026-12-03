"""The headless (pure ``input()``) setup fallback (Task 28).

When the textual wizard cannot run — no terminal, a rendering failure,
any exception at all — the same questions are asked with plain
``input()``: every question offers a default (Enter accepts it) and
invalid answers are re-asked.  ``^C`` or EOF cancels (``None``).
"""

from __future__ import annotations

from pathlib import Path

from gwb.auth import owner
from gwb.config import Config, parse_config, save_config

#: Port range accepted by the wizard (parse_config allows 1-65535, but
#: ports below 1024 need privileges, so the wizard refuses them).
PORT_MIN, PORT_MAX = 1024, 65535


def _ask(prompt: str, default: str) -> str:
    """One question with a visible default; Enter takes the default.

    An exhausted stdin (StopIteration — no more queued answers) counts
    as taking the default rather than cancelling; a real EOF or ^C
    raises and is turned into ``None`` by :func:`headless_wizard`.
    """
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{prompt}{suffix}: ")
    except StopIteration:
        return default
    return answer.strip() or default


def headless_wizard(current: dict | None = None) -> dict | None:
    """Ask language, port, workspace and connect mode; the result dict.

    Returns None on ^C/EOF.  Invalid answers are re-asked with the
    same prompt.
    """
    cur = dict(current) if current else {}
    try:
        language = _ask("Language en/zh", cur.get("language") or "en").lower()
        while language not in ("en", "zh"):
            language = _ask("Language en/zh", "en").lower()

        port = cur.get("listenPort") or 7676
        while True:
            try:
                port = int(_ask("Port", str(port)))
            except ValueError:
                continue
            if PORT_MIN <= port <= PORT_MAX:
                break

        workspace_raw = ";".join(cur.get("workspace") or [str(Path.home())])
        while True:
            workspace_raw = _ask("Workspace roots (;-separated)", workspace_raw)
            workspace = [p.strip() for p in workspace_raw.split(";") if p.strip()]
            if workspace and all(Path(p).is_dir() for p in workspace):
                break

        connect = cur.get("connect") or "local"
        while connect not in ("local", "tailscale", "cloudflare", "public"):
            connect = _ask("Connect local/tailscale/cloudflare/public", "local").lower()

        base_url = cur.get("publicBaseUrl")
        if connect == "public":
            while not (base_url or "").startswith("https://"):
                base_url = _ask("Public base URL (https://...)", "") or None
    except (EOFError, KeyboardInterrupt):
        return None
    return {
        "language": language,
        "connect": connect,
        "listenPort": port,
        "workspace": workspace,
        "publicBaseUrl": base_url if connect == "public" else None,
    }


def apply_result(result: dict, config_dir: Path) -> str:
    """Persist *result* as config.json and ensure the owner token.

    Returns the freshly generated password (shown once) or "" when
    auth.json already held one.
    """
    data = dict(result)
    data.setdefault("shell", "git-bash")
    cfg: Config = parse_config(data)
    save_config(cfg)
    token, created = owner.ensure_owner_token(config_dir)
    # The plaintext exists exactly once: a stored credential is only a
    # hash, so nothing is printed again.
    return token if created else ""
