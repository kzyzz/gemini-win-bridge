"""Process-stop primitives for command tasks.

This is the only module in the whole package allowed to touch the
``signal`` machinery (cleanliness rule W-03): every other layer —
runner, terminate, tools — must go through :func:`send_graceful` or
:func:`hard_kill`, so a single grep proves the layering.
"""

from __future__ import annotations

import signal
import sys


def graceful_event() -> int:
    """The event used to ask a process to stop on its own.

    On Windows that is ``CTRL_BREAK_EVENT``: a task process created
    with ``CREATE_NEW_PROCESS_GROUP`` lives in a process group of its
    own, so the event reaches the whole command tree without ever
    touching gwb's own console group.  Other platforms fall back to
    ``SIGTERM``.
    """
    if sys.platform == "win32":
        return signal.CTRL_BREAK_EVENT
    return signal.SIGTERM


def send_graceful(proc) -> bool:
    """Deliver the graceful stop event to *proc*.

    Returns False — without raising — when the event could not be
    sent: the transport is already closed, the event is unsupported,
    or the process has no console that can receive it.  Callers must
    escalate to a tree kill instead of waiting.
    """
    try:
        proc.send_signal(graceful_event())
    except (ValueError, OSError):
        return False
    return True


def hard_kill(proc) -> None:
    """Kill *proc* unconditionally — the last-resort stop.

    Errors are swallowed on purpose: by the time this runs, the
    process may have died between the caller's liveness check and the
    kill, which is exactly the outcome we wanted.  ``ValueError``
    covers unsupported events on a closed transport, ``OSError`` the
    already-exited process race.
    """
    try:
        proc.kill()
    except (ValueError, OSError):
        pass
