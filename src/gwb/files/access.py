r"""Access control: workspace whitelist plus sensitive-path blacklist.

Every filesystem tool resolves user-supplied paths through
:class:`PathGuard` before touching the disk.  The guard compares
canonicalized real paths, so 8.3 short names, symlinks, junctions,
subst drives, case tricks and ``\\?\`` prefixes cannot smuggle a path
across the whitelist or blacklist boundary.
"""

from __future__ import annotations

import os
from pathlib import Path

from gwb.files.paths import (
    PathError,
    is_absolute,
    is_within,
    resolve_real,
)
from gwb.i18n import t

#: Sensitive POSIX locations, mapped under ``%USERPROFILE%``.
POSIX_SENSITIVE = (
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    ".docker",
    ".gemini",
    ".azure",
    ".password-store",
    ".config/gh",
    ".config/gcloud",
    ".config/configstore",
    ".config/op",
    ".local/share/keyrings",
    ".netrc",
    ".git-credentials",
    ".pypirc",
    ".npmrc",
)


def sensitive_paths(config_dir: Path | None) -> list[str]:
    r"""Sensitive locations that file tools must never touch.

    - every entry of :data:`POSIX_SENSITIVE` under ``%USERPROFILE%``
    - ``%APPDATA%\Microsoft\Credentials``
    - ``%LOCALAPPDATA%\Microsoft\Credentials``
    - *config_dir* itself, when not None

    Entries are returned in ``resolve_real`` form so that ``is_within``
    comparisons are exact.
    """
    out: list[str] = []
    home = os.environ.get("USERPROFILE") or str(Path.home())
    for item in POSIX_SENSITIVE:
        out.append(resolve_real(os.path.join(home, item)))
    for var in ("APPDATA", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            out.append(resolve_real(os.path.join(base, "Microsoft", "Credentials")))
    # Full-drive workspaces must still exclude the bridge's executable code,
    # browser profiles, and Windows identity data.
    for var, paths in (
        ("LOCALAPPDATA", (
            "GeminiWinBridge/source", "GeminiWinBridge/venv",
            "Google/Chrome/User Data", "Google/Gemini",
            "Microsoft/Edge/User Data", "Microsoft/Edge SxS/User Data",
            "BraveSoftware/Brave-Browser/User Data", "Mozilla",
            "Microsoft/Vault", "Microsoft/TokenBroker",
            "Microsoft/IdentityCache", "Microsoft/OneAuth",
        )),
        ("APPDATA", (
            "Mozilla", "Opera Software", "Microsoft/Protect",
            "Microsoft/Vault", "Microsoft/SystemCertificates",
        )),
        ("WINDIR", ("",)),
    ):
        base = os.environ.get(var)
        if base:
            out.extend(resolve_real(os.path.join(base, part)) for part in paths)
    if config_dir is not None:
        out.append(resolve_real(str(config_dir)))
    return out


def _is_write_blocked(real: str) -> bool:
    """True when *real* targets a persistence path blocked for file writes."""
    norm = real.replace("\\", "/").lower()
    for suffix in ("/.git/hooks", "/.git/config"):
        if norm.endswith(suffix) or f"{suffix}/" in norm:
            return True
    return False


def _is_credential_path(path: str) -> bool:
    """Recognize common credential files anywhere in a workspace."""
    for part in path.replace("\\", "/").casefold().split("/"):
        name = part.split(":", 1)[0].rstrip(". ")
        if name == ".env" or (
            name.startswith(".env.")
            and name not in {".env.example", ".env.sample", ".env.template"}
        ):
            return True
        if name in {".git-credentials", ".netrc", ".npmrc", ".pypirc"}:
            return True
        if name.endswith((".p12", ".pfx", ".kdbx")):
            return True
    return False


def validate_workspace_root(raw: str, cfg_dir: Path | None) -> str:
    """Normalize *raw* via ``resolve_real`` and reject missing or sensitive dirs."""
    if not raw or not is_absolute(raw):
        raise ValueError(f"workspace path must be absolute: {raw!r}")
    real = resolve_real(raw)
    if not os.path.isdir(real):
        raise ValueError(f"directory does not exist: {real}")
    if _is_credential_path(raw) or _is_credential_path(real) or any(
        is_within(real, sens) for sens in sensitive_paths(cfg_dir)
    ):
        raise ValueError(f"cannot add sensitive/credential directory as workspace root: {real}")
    return real


class PathGuard:
    """Gate between raw user paths and the filesystem.

    *roots* is the workspace whitelist, *sensitive* the blacklist; both
    are stored resolved, so aliases (short names, links, case variants)
    of the same location are recognized.  *lang* selects the language of
    :class:`~gwb.files.paths.PathError` messages.
    """

    def __init__(self, roots: list[str], sensitive: list[str], lang: str = "en"):
        self.roots = [resolve_real(r) for r in roots]
        self._sensitive = [resolve_real(s) for s in sensitive]
        self.lang = lang

    def resolve_read(self, raw: str) -> str:
        """Resolve a read target; raise PathError when not permitted."""
        return self._resolve(raw)

    def resolve_write(self, raw: str) -> str:
        """Resolve a write target; raise PathError when not permitted."""
        real = self._resolve(raw)
        if _is_write_blocked(real):
            raise PathError(t("tool.path_sensitive", self.lang))
        return real

    def is_hidden(self, real: str) -> bool:
        """True if resolved path *real* lies inside a sensitive location."""
        return _is_credential_path(real) or any(is_within(real, s) for s in self._sensitive)

    def workspace_for(self, raw: str) -> str | None:
        """Return the deepest configured root containing *raw*, or None."""
        if not raw or not is_absolute(raw):
            return None
        real = resolve_real(raw)
        if self.is_hidden(real):
            return None
        matches = [r for r in self.roots if is_within(real, r)]
        if not matches:
            return None
        return max(matches, key=len)

    def _resolve(self, raw: str) -> str:
        if not is_absolute(raw):
            raise PathError(t("tool.path_relative", self.lang))
        real = resolve_real(raw)
        raw_n = os.path.normcase(os.path.normpath(raw))
        if self.is_hidden(raw_n) or self.is_hidden(real):
            raise PathError(t("tool.path_sensitive", self.lang))
        for r in self.roots:
            if is_within(real, r):
                return real
        raise PathError(t("tool.path_outside", self.lang))
