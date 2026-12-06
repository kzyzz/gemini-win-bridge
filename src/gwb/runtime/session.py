"""Session identity, per-session state and idle-session cleanup.

The session id travels in a ``ContextVar`` so every layer of a request
(HTTP, stdio, Code Mode) can attribute tool calls, claims, audit
entries and tasks to the same session without threading it through
every signature.
"""

from __future__ import annotations

import os
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Callable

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

    def __init__(self, idle_s: int, *, claim_lease_s: int = CLAIM_LEASE_S) -> None:
        self.idle_s = idle_s
        self._sessions: dict[str, Session] = {}
        self.workspace_claims = WorkspaceClaimStore(lease_s=claim_lease_s)
        self.workspace_tasks: dict[str, TaskRegistry] = {}
        self.workspace_fences: dict[str, str] = {}
        self.last_active_workspace: str | None = None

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
