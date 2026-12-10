import secrets
import time
from dataclasses import dataclass

from gwb.constants import APPROVAL_MAX, APPROVAL_TTL_S


@dataclass
class Approval:
    id: str
    session_id: str
    command: str
    reason: str
    created: float
    approved: bool = False
    workspace: str | None = None
    logical_session: str | None = None


class Approvals:
    def __init__(self, ttl_s: int = APPROVAL_TTL_S, max_pending: int = APPROVAL_MAX):
        self.ttl_s = ttl_s
        self.max_pending = max_pending
        self._items: dict[str, Approval] = {}

    def _purge(self, now: float) -> None:
        for key in [k for k, a in self._items.items() if now - a.created > self.ttl_s]:
            del self._items[key]

    def create(
        self,
        session_id: str,
        command: str,
        reason: str,
        now: float | None = None,
        *,
        workspace: str | None = None,
        logical_session: str | None = None,
    ) -> Approval:
        now = time.time() if now is None else now
        self._purge(now)
        for pending in self._items.values():
            if (
                not pending.approved
                and pending.session_id == session_id
                and pending.command == command
                and pending.workspace == workspace
            ):
                return pending
        while len(self._items) >= self.max_pending:
            del self._items[next(iter(self._items))]
        approval = Approval(
            secrets.token_hex(6),
            session_id,
            command,
            reason,
            now,
            workspace=workspace,
            logical_session=logical_session,
        )
        self._items[approval.id] = approval
        return approval

    def pending(
        self,
        now: float | None = None,
        *,
        workspace: str | None = None,
        logical_session: str | None = None,
    ) -> list[Approval]:
        """The approvals still awaiting the owner's decision."""
        now = time.time() if now is None else now
        self._purge(now)
        out = [a for a in self._items.values() if not a.approved]
        if workspace is not None:
            out = [a for a in out if a.workspace == workspace]
        if logical_session is not None:
            out = [a for a in out if a.logical_session == logical_session]
        return out

    def approve(self, approval_id: str) -> Approval | None:
        self._purge(time.time())
        approval = self._items.get(approval_id)
        if approval is not None:
            approval.approved = True
        return approval

    def deny(self, approval_id: str) -> bool:
        return self._items.pop(approval_id, None) is not None

    def consume(
        self,
        command: str,
        session_id: str,
        now: float | None = None,
        *,
        workspace: str | None = None,
        allow_workspace_match: bool = False,
    ) -> Approval | None:
        now = time.time() if now is None else now
        self._purge(now)
        for key, approval in list(self._items.items()):
            if not approval.approved or approval.command != command:
                continue
            same_session = approval.session_id == session_id
            same_workspace = (
                allow_workspace_match
                and workspace is not None
                and approval.workspace == workspace
            )
            if same_session or same_workspace:
                del self._items[key]
                return approval
        return None
