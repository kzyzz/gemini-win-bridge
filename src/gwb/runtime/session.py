"""Session identity, per-session state and idle-session cleanup.

The session id travels in a ``ContextVar`` so every layer of a request
(HTTP, stdio, Code Mode) can attribute tool calls, claims, audit
entries and tasks to the same session without threading it through
every signature.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from gwb.commands.tasks import TaskRegistry
from gwb.constants import CLAIM_LEASE_S
from gwb.files.paths import resolve_real
from gwb.runtime.claims import Claims, WorkspaceClaimStore

CONFINEMENT_MODES = ("open", "write_fence", "full_jail")

_session_id: ContextVar[str] = ContextVar("gwb_session_id", default="stateless")
_readonly_endpoint: ContextVar[bool] = ContextVar("gwb_readonly_endpoint", default=False)


def current_session_id() -> str:
    """The session id of the current context (``"stateless"`` by default)."""
    return _session_id.get()


def bind_session(sid: str) -> Token:
    """Bind *sid* to the current context; returns the reset token."""
    return _session_id.set(sid)


def reset_session(tok: Token) -> None:
    """Restore the previous session binding using *tok*."""
    _session_id.reset(tok)


def is_readonly_endpoint() -> bool:
    """True when the current tool call entered through ``/mcp/readonly``."""
    return _readonly_endpoint.get()


def bind_readonly(flag: bool) -> Token:
    """Bind the readonly-endpoint flag to the current context."""
    return _readonly_endpoint.set(flag)


def reset_readonly(tok: Token) -> None:
    """Restore the previous readonly-endpoint binding."""
    _readonly_endpoint.reset(tok)


@dataclass
class Session:
    """Per-session state: claims, activity time, confinement and task registry."""

    id: str
    claims: Claims = field(default_factory=Claims)
    last_active: float = field(default_factory=time.time)
    tasks: TaskRegistry = field(default_factory=TaskRegistry)
    confinement: str = "open"
    bound_root: str | None = None

    def bind_root(self, path: str) -> str:
        """Bind *path*'s directory as ``bound_root`` on first access."""
        if self.bound_root is None:
            real = resolve_real(path)
            self.bound_root = real if os.path.isdir(real) else os.path.dirname(real)
        return self.bound_root


class SessionStore:
    """All live sessions, with idle-timeout cleanup."""

    def __init__(
        self,
        idle_s: int,
        *,
        claim_lease_s: int = CLAIM_LEASE_S,
        fences_path: Path | None = None,
    ) -> None:
        self.idle_s = idle_s
        self._sessions: dict[str, Session] = {}
        self.workspace_claims = WorkspaceClaimStore(lease_s=claim_lease_s)
        self.workspace_tasks: dict[str, TaskRegistry] = {}
        self.workspace_fences: dict[str, str] = {}
        self.last_active_workspace: str | None = None
        self._fences_path = fences_path
        self._load_fences()

    def _load_fences(self) -> None:
        if self._fences_path is None or not self._fences_path.is_file():
            return
        try:
            raw = json.loads(self._fences_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        for ws, mode in raw.items():
            if isinstance(ws, str) and mode in CONFINEMENT_MODES:
                self.workspace_fences[resolve_real(ws)] = mode

    def _save_fences(self) -> None:
        if self._fences_path is None:
            return
        try:
            self._fences_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._fences_path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(self.workspace_fences, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, self._fences_path)
        except OSError:
            pass

    def set_workspace_fence(self, workspace: str, mode: str) -> None:
        """Persist confinement *mode* for normalized *workspace*."""
        if mode not in CONFINEMENT_MODES:
            raise ValueError(f"invalid confinement mode: {mode!r}")
        self.workspace_fences[resolve_real(workspace)] = mode
        self._save_fences()

    def get_workspace_fence(self, workspace: str) -> str | None:
        """Return persisted confinement mode for *workspace*, or None."""
        return self.workspace_fences.get(resolve_real(workspace))

    @staticmethod
    def logical_key_for(workspace: str) -> str:
        """Stable logical session key (sha256[:16]) for *workspace*."""
        return hashlib.sha256(resolve_real(workspace).encode("utf-8")).hexdigest()[:16]

    def migrate_legacy_sessions(self, guard: Any, audit: Any = None) -> int:
        """Migrate legacy per-session state to workspace keys; discard orphans."""
        discarded = 0
        for sid, sess in list(self._sessions.items()):
            has_state = (
                bool(sess.claims.paths)
                or bool(sess.tasks.all())
                or sess.confinement != "open"
            )
            if not has_state:
                continue
            ws = guard.workspace_for(sess.bound_root) if sess.bound_root else None
            if ws is None:
                sess.claims.paths.clear()
                sess.tasks._tasks.clear()
                sess.confinement = "open"
                discarded += 1
                if audit is not None:
                    audit.add(
                        sid,
                        "session_migrate",
                        {"reason": "no_workspace"},
                        True,
                        "discarded orphan state",
                        event="session_migrate_orphan",
                    )
                continue
            for p in sess.claims.paths:
                self.workspace_claims.claim(ws, p, sid)
            ws_reg = self.tasks_for_workspace(ws)
            for task in sess.tasks.all():
                ws_reg._tasks[task.id] = task
            if sess.confinement != "open" and ws not in self.workspace_fences:
                self.set_workspace_fence(ws, sess.confinement)
        return discarded

    def tasks_for_workspace(self, workspace: str) -> TaskRegistry:
        """Return the TaskRegistry bound to normalized *workspace*."""
        key = resolve_real(workspace)
        reg = self.workspace_tasks.get(key)
        if reg is None:
            reg = TaskRegistry()
            self.workspace_tasks[key] = reg
        return reg

    def record_workspace_activity(self, workspace: str | None) -> None:
        """Remember the most recently active normalized workspace."""
        if workspace:
            self.last_active_workspace = resolve_real(workspace)

    def has(self, sid: str) -> bool:
        """True if *sid* currently exists in the store."""
        return sid in self._sessions

    def get(self, sid: str) -> Session:
        """Return the session for *sid*, creating it when missing.

        Every ``get`` refreshes ``last_active``.
        """
        session = self._sessions.get(sid)
        if session is None:
            session = Session(id=sid)
            self._sessions[sid] = session
        session.last_active = time.time()
        return session

    def touch(self, sid: str) -> None:
        """Refresh *sid*'s activity, creating the session if needed."""
        self.get(sid)

    def all(self) -> list[Session]:
        """All live sessions, in creation order."""
        return list(self._sessions.values())

    def cleanup(
        self, now: float, is_busy: Callable[[Session], bool] | None = None
    ) -> int:
        """Drop idle sessions and return how many were removed.

        A session is removed when ``now - last_active > idle_s`` and
        ``is_busy`` (when given) reports it not busy — busy sessions
        keep running tasks or an in-flight execution.
        """
        stale = [
            session
            for session in self._sessions.values()
            if now - session.last_active > self.idle_s
            and not (is_busy is not None and is_busy(session))
        ]
        for session in stale:
            del self._sessions[session.id]
        return len(stale)
