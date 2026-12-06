"""The tool dispatcher: session binding, audit and error normalization.

Every tool call — whether it arrives over HTTP, stdio, or as a callback
from a Code Mode subprocess — goes through :meth:`Dispatcher.call`.  The
dispatcher binds the caller's session id, invokes the handler, converts
exceptions into model-facing error blocks and records every call in the
audit log with a compact result summary.  Handlers therefore never wrap
their own work in ``try/except``: they raise :class:`ToolError` (or let
``PathError``/``ValueError``/``ConfigError`` escape) and the dispatcher
does the rest.

Content blocks handed back to callers are only ever ``text`` or
``image``; the audit log stores a summarized copy of them (first
:data:`AUDIT_SUMMARY_CHARS` characters per text block, and the base64
*length* instead of the image body), so the log never grows with a
large read.
"""

from __future__ import annotations

from typing import Awaitable, Callable

from gwb.config import ConfigError
from gwb.constants import AUDIT_SUMMARY_CHARS
from gwb.context import AppContext
from gwb.files.paths import PathError
from gwb.i18n import t
from gwb.runtime.session import (
    bind_readonly,
    bind_session,
    current_session_id,
    reset_readonly,
    reset_session,
)

#: What a tool handler looks like: async, receives the app context and
#: the call's arguments, and returns a list of content blocks.
Handler = Callable[[AppContext, dict], Awaitable[list[dict]]]


class ToolError(Exception):
    """A user-facing tool failure; ``str(e)`` is shown to the model."""


def text(s: str) -> dict:
    """Build a text content block."""
    return {"type": "text", "text": s}


def req(args: dict, key: str) -> str:
    """The required argument *key* as a string.

    Strings pass through; numbers (bools excluded) are stringified.
    A missing, ``None`` or otherwise unconvertible value raises
    ``ToolError("<key> is required")``.
    """
    value = args.get(key)
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    raise ToolError(f"{key} is required")


def opt_int(args: dict, key: str, default: int | None) -> int | None:
    """Optional integer argument *key*, defaulting to *default*.

    Accepts a real ``int`` or a pure-digit string; anything else
    (including booleans and floats) raises
    ``ToolError("<key> must be an integer")``.
    """
    value = args.get(key)
    if value is None:
        return default
    if isinstance(value, bool):
        raise ToolError(f"{key} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    raise ToolError(f"{key} must be an integer")


def opt_bool(args: dict, key: str, default: bool) -> bool:
    """Optional boolean argument *key*, defaulting to *default*.

    Accepts a real ``bool`` or the strings ``"true"``/``"false"``
    (case-insensitive); anything else raises
    ``ToolError("<key> must be a boolean")``.
    """
    value = args.get(key)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low == "true":
            return True
        if low == "false":
            return False
    raise ToolError(f"{key} must be a boolean")


def summarize(blocks: list[dict]) -> list[dict]:
    """A log-safe copy of *blocks*.

    Text blocks keep only their first ``AUDIT_SUMMARY_CHARS``
    characters; image blocks are reduced to their base64 length, so the
    image body never enters the audit log.
    """
    out: list[dict] = []
    for block in blocks:
        if block.get("type") == "text":
            out.append(
                {"type": "text", "text": str(block.get("text", ""))[:AUDIT_SUMMARY_CHARS]}
            )
        elif block.get("type") == "image":
            out.append({"type": "image", "bytes": len(block.get("data") or "")})
        else:
            out.append({"type": block.get("type")})
    return out


class Dispatcher:
    """Routes tool calls to handlers with auditing and error handling."""

    def __init__(
        self, ctx: AppContext, handlers: dict[str, Handler], *, readonly: bool = False
    ) -> None:
        self._ctx = ctx
        self._handlers = handlers
        self._readonly = readonly

    def tool_names(self) -> list[str]:
        """The registered tool names, in registration order."""
        return list(self._handlers)

    async def call(
        self, name: str, args: dict | None, session_id: str | None = None
    ) -> tuple[list[dict], bool]:
        """Invoke tool *name*; return ``(blocks, is_error)``.

        When *session_id* is non-empty it is bound for the duration of
        the call (and unbound again afterwards); otherwise the call runs
        under whatever session the current context already carries.
        Every outcome — including unknown tools — is audited under the
        effective session id.
        """
        call_args = args if args is not None else {}
        effective_sid = session_id or current_session_id()
        is_new_session = bool(session_id and not self._ctx.sessions.has(effective_sid))
        token = bind_session(session_id) if session_id else None
        ro_token = bind_readonly(True) if self._readonly else None
        try:
            ws_hint = self._workspace_for_args(call_args)
            logical_key = (
                self._ctx.sessions.logical_key_for(ws_hint)
                if ws_hint and getattr(self._ctx.config, "logical_session", True)
                else None
            )
            if is_new_session:
                self._ctx.sessions.get(effective_sid)
                self._ctx.audit.add(
                    effective_sid,
                    "session_new",
                    {},
                    True,
                    "created",
                    event="session_new",
                    workspace=ws_hint,
                    logical_session=logical_key,
                )
            if ws_hint and getattr(self._ctx.config, "logical_session", True):
                persisted_fence = self._ctx.sessions.get_workspace_fence(ws_hint)
                if persisted_fence is not None:
                    sess = self._ctx.session()
                    sess.confinement = persisted_fence
                    if sess.bound_root is None:
                        sess.bound_root = ws_hint
            handler = self._handlers.get(name)
            if handler is None:
                blocks = [text(t("tool.unknown", self._ctx.lang))]
                self._record(name, call_args, blocks, ok=False, reason="unknown_tool")
                return blocks, True
            try:
                blocks = await handler(self._ctx, call_args)
            except PathError as e:
                blocks = [text(str(e))]
                self._record(name, call_args, blocks, ok=False, reason="path_denied")
                return blocks, True
            except (ToolError, ValueError, ConfigError) as e:
                msg = str(e)
                blocks = [text(msg)]
                reason = _classify_error_reason(msg)
                event = "claim_conflict" if reason == "claim_conflict" else "tool_call"
                self._record(
                    name, call_args, blocks, ok=False, event=event, reason=reason
                )
                return blocks, True
            except Exception as e:
                # Unexpected failures surface as the exception type name
                # only: no message, no stack, nothing leaks to the model.
                blocks = [text(f"internal error: {type(e).__name__}")]
                self._record(
                    name, call_args, blocks, ok=False, reason=type(e).__name__
                )
                return blocks, True
            self._record(name, call_args, blocks, ok=True)
            return blocks, False
        finally:
            if ro_token is not None:
                reset_readonly(ro_token)
            if token is not None:
                reset_session(token)

    def _workspace_for_args(self, args: dict) -> str | None:
        candidates: list[str] = []
        for key in ("Path", "path", "Workspace", "workspace"):
            val = args.get(key)
            if isinstance(val, str) and val:
                candidates.append(val)
        paths_val = args.get("Paths") or args.get("paths")
        if isinstance(paths_val, list):
            for p in paths_val:
                if isinstance(p, str) and p:
                    candidates.append(p)
        patches_val = args.get("Patches") or args.get("patches")
        if isinstance(patches_val, list):
            for item in patches_val:
                if isinstance(item, dict) and isinstance(item.get("Path"), str):
                    candidates.append(item["Path"])
        for raw in candidates:
            ws = self._ctx.guard.workspace_for(raw)
            if ws is not None:
                return ws
        sid = current_session_id()
        if self._ctx.sessions.has(sid):
            bound = self._ctx.sessions.get(sid).bound_root
            if bound:
                return self._ctx.guard.workspace_for(bound) or bound
        return None

    def _record(
        self,
        name: str,
        args: dict,
        blocks: list[dict],
        ok: bool,
        *,
        event: str = "tool_call",
        reason: str | None = None,
    ) -> None:
        """Append the audit entry for this call under the live session."""
        ws = self._workspace_for_args(args)
        logical_key = (
            self._ctx.sessions.logical_key_for(ws)
            if ws and getattr(self._ctx.config, "logical_session", True)
            else None
        )
        self._ctx.audit.add(
            current_session_id(),
            name,
            args,
            ok,
            summarize(blocks),
            event=event,
            reason=reason,
            workspace=ws,
            logical_session=logical_key,
        )


def _classify_error_reason(msg: str) -> str:
    low = msg.lower()
    if "claimed by" in low or "claim conflict" in low or "已被" in msg and "认领" in msg:
        return "claim_conflict"
    if "emergency read-only" in low or "紧急只读" in msg:
        return "emergency_readonly"
    if "approval" in low or "审批" in msg:
        return "approval_required"
    if "confinement" in low or "围栏" in msg:
        return "confinement_denied"
    return "error"


# The handler modules import *this* module (ToolError, text, the
# parameter readers), so they can only be imported once everything above
# is defined.  HANDLERS therefore sits at the very end of the file, and
# importers should import ``gwb.tools.dispatcher`` first — which every
# consumer (Task 20's server assembly, the tests) does.  Task 19's
# command_tools is merged here; Task 22 adds codemode_tools the same way.
from gwb.tools import command_tools, file_tools, info_tools, search_tools  # noqa: E402

HANDLERS: dict[str, Handler] = {
    **file_tools.handlers(),
    **search_tools.handlers(),
    **command_tools.handlers(),
    **info_tools.handlers(),
}
