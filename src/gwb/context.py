"""Application context: the one object that wires the runtime together.

Every transport (HTTP, stdio, a Code Mode subprocess callback) builds its
tool calls on the same :class:`AppContext`, so configuration, the path
guard, sessions, auditing and approvals behave identically no matter
which entrance a call came through.
"""

from __future__ import annotations

from dataclasses import dataclass

from gwb.config import Config
from gwb.files.access import PathGuard
from gwb.runtime.audit import AuditLog
from gwb.runtime.session import Session, SessionStore, current_session_id
from gwb.security.approvals import Approvals


@dataclass
class AppContext:
    """Everything a tool handler needs, shared by the whole server."""

    config: Config
    guard: PathGuard
    sessions: SessionStore
    audit: AuditLog
    approvals: Approvals
    lang: str
    #: Whether ``Confirm=true`` may be honored for dangerous commands;
    #: stdio mode has no approval page, so it sets this to False.
    dangerous_ok: bool = True
    #: Approval page URL shown to the model (``tool.dangerous``).
    web_base: str = "http://127.0.0.1:7676/web"
    #: Public MCP address in remote mode; None while purely local.
    public_url: str | None = None
    #: ExecutionManager, injected in Task 22; None until then.
    executions: object | None = None

    def session(self) -> Session:
        """The session bound to the current context, created on demand.

        Uses the session id from the session contextvar, so a handler
        simply calls ``ctx.session()`` and lands in the session the
        dispatcher bound for this call (``"stateless"`` by default).
        """
        return self.sessions.get(current_session_id())
