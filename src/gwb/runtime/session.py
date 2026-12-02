"""Session identity, per-session state and idle-session cleanup.

The session id travels in a ``ContextVar`` so every layer of a request
(HTTP, stdio, Code Mode) can attribute tool calls, claims, audit
entries and tasks to the same session without threading it through
every signature.
"""

from __future__ import annotations

import time
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Callable

from gwb.commands.tasks import TaskRegistry
from gwb.runtime.claims import Claims

_session_id: ContextVar[str] = ContextVar("gwb_session_id", default="stateless")


def current_session_id() -> str:
    """The session id of the current context (``"stateless"`` by default)."""
    return _session_id.get()


def bind_session(sid: str) -> Token:
    """Bind *sid* to the current context; returns the reset token."""
    return _session_id.set(sid)


def reset_session(tok: Token) -> None:
    """Restore the previous session binding using *tok*."""
    _session_id.reset(tok)


@dataclass
class Session:
    """Per-session state: claims, activity time and task registry."""

    id: str
    claims: Claims = field(default_factory=Claims)
    last_active: float = field(default_factory=time.time)
    tasks: TaskRegistry = field(default_factory=TaskRegistry)


class SessionStore:
    """All live sessions, with idle-timeout cleanup."""

    def __init__(self, idle_s: int) -> None:
        self.idle_s = idle_s
        self._sessions: dict[str, Session] = {}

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
