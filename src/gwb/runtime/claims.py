"""Write-path claims (design §5.7) and workspace-keyed leased claims (C-02).

A session or workspace claims every path it writes.  Before writing path *p*,
callers check ``conflict(p)`` (in ``strict`` mode) or
``WorkspaceClaimStore.conflict_for(ws, p)`` (in ``workspace`` mode).  All
comparisons run through ``resolve_real`` so drive-letter case, slashes, 8.3
short names, subst drives, symlinks and junctions fold into one canonical form.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from gwb.constants import CLAIM_LEASE_S
from gwb.files.paths import is_within, resolve_real


class Claims:
    """The set of paths one session has written, in canonical form."""

    def __init__(self) -> None:
        self.paths: set[str] = set()

    def claim(self, path: str) -> None:
        """Add *path* to the claimed set, stored via ``resolve_real``."""
        self.paths.add(resolve_real(path))

    def conflict(self, path: str) -> bool:
        """True if *path* overlaps any claimed path."""
        p = resolve_real(path)
        return any(is_within(p, q) or is_within(q, p) for q in self.paths)


@dataclass
class WorkspaceClaim:
    """A leased write claim keyed by ``(workspace_real, path_real)``."""

    workspace: str
    path: str
    claimed_at: float
    last_active: float
    session_id: str


class WorkspaceClaimStore:
    """Leased write claims keyed by ``(workspace_real, path_real)``."""

    def __init__(self, lease_s: int = CLAIM_LEASE_S) -> None:
        self.lease_s = max(1, lease_s)
        self._claims: dict[tuple[str, str], WorkspaceClaim] = {}

    def purge_expired(self, now: float | None = None) -> int:
        """Remove claims idle longer than ``lease_s``; return removed count."""
        ref = time.time() if now is None else now
        expired = [
            key
            for key, item in self._claims.items()
            if ref - item.last_active > self.lease_s
        ]
        for key in expired:
            del self._claims[key]
        return len(expired)

    def claim(
        self,
        workspace: str,
        path: str,
        session_id: str,
        *,
        now: float | None = None,
    ) -> WorkspaceClaim:
        """Record or refresh a claim on ``(resolve_real(workspace), resolve_real(path))``."""
        ref = time.time() if now is None else now
        self.purge_expired(ref)
        ws_real = resolve_real(workspace)
        p_real = resolve_real(path)
        key = (ws_real, p_real)
        existing = self._claims.get(key)
        if existing is not None:
            existing.last_active = ref
            existing.session_id = session_id
            return existing
        entry = WorkspaceClaim(
            workspace=ws_real,
            path=p_real,
            claimed_at=ref,
            last_active=ref,
            session_id=session_id,
        )
        self._claims[key] = entry
        return entry

    def conflict_for(
        self, workspace: str, path: str, *, now: float | None = None
    ) -> WorkspaceClaim | None:
        """Return the conflicting claim from another workspace, or None."""
        ref = time.time() if now is None else now
        self.purge_expired(ref)
        ws_real = resolve_real(workspace)
        p_real = resolve_real(path)
        for (other_ws, claimed_path), entry in self._claims.items():
            if other_ws == ws_real:
                continue
            if is_within(p_real, claimed_path) or is_within(claimed_path, p_real):
                return entry
        return None

    def release(self, workspace: str, path: str) -> bool:
        """Manually release a claim; return True if it existed."""
        key = (resolve_real(workspace), resolve_real(path))
        return self._claims.pop(key, None) is not None

    def list_active(self, now: float | None = None) -> list[WorkspaceClaim]:
        """All non-expired workspace claims, sorted by workspace and path."""
        ref = time.time() if now is None else now
        self.purge_expired(ref)
        return sorted(
            self._claims.values(), key=lambda c: (c.workspace, c.path)
        )
