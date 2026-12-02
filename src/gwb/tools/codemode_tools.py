"""Handlers for the Code Mode tools: execute, poll_execution, cancel_execution.

``execute`` starts a snippet for the caller's session, waits up to
``yield_time_ms`` — clamped to the same 500–10000 ms window
``run_command`` uses — and returns a JSON snapshot of the execution; a
snippet that needs longer is followed up with ``poll_execution`` and
stopped early with ``cancel_execution`` (which reports the state of an
already-finished execution rather than failing).  Without an
ExecutionManager attached to the context — a mode where Code Mode is
disabled — every tool answers with a mode-level refusal.
"""

from __future__ import annotations

import json

from gwb.constants import WAIT_MS_MAX, WAIT_MS_MIN
from gwb.context import AppContext
from gwb.tools.dispatcher import Handler, ToolError, opt_int, req, text

#: ``execute`` waits this long before returning a still-running
#: snapshot (user-confirmed default); ``poll_execution`` waits longer.
_EXECUTE_YIELD_MS = 5000
_POLL_YIELD_MS = 10000


def _manager(ctx: AppContext):
    """The context's ExecutionManager, or the mode-level refusal."""
    if ctx.executions is None:
        raise ToolError("Code Mode is not available in this mode")
    return ctx.executions


def _yield_ms(args: dict, default: int) -> int:
    """``yield_time_ms`` clamped to the shared 500–10000 ms window."""
    return max(WAIT_MS_MIN, min(WAIT_MS_MAX, opt_int(args, "yield_time_ms", default)))


def _snapshot_text(mgr, ex) -> str:
    """One execution as JSON text."""
    return json.dumps(mgr.snapshot(ex), ensure_ascii=False)


async def _execute(ctx: AppContext, args: dict) -> list[dict]:
    mgr = _manager(ctx)
    ex = await mgr.start(ctx.session().id, req(args, "code"))
    await mgr.wait(ex, _yield_ms(args, _EXECUTE_YIELD_MS))
    return [text(_snapshot_text(mgr, ex))]


async def _poll_execution(ctx: AppContext, args: dict) -> list[dict]:
    mgr = _manager(ctx)
    ex = mgr.get(req(args, "execution_id"))
    if ex is None:
        raise ToolError("unknown execution_id")
    await mgr.wait(ex, _yield_ms(args, _POLL_YIELD_MS))
    return [text(_snapshot_text(mgr, ex))]


async def _cancel_execution(ctx: AppContext, args: dict) -> list[dict]:
    mgr = _manager(ctx)
    ex = mgr.get(req(args, "execution_id"))
    if ex is None:
        raise ToolError("unknown execution_id")
    await mgr.cancel(ex)
    return [text(_snapshot_text(mgr, ex))]


def handlers() -> dict[str, Handler]:
    """The Code Mode tool handlers, keyed by tool name."""
    return {
        "execute": _execute,
        "poll_execution": _poll_execution,
        "cancel_execution": _cancel_execution,
    }
