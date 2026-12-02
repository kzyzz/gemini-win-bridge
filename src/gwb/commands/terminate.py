"""Whole-tree process termination for command tasks (design §5.3, W-02).

Killing only the direct child is not enough: a ``bash -c`` script can
spawn its own workers, and any of them can keep the task's output
pipe open long after the shell itself is gone.  The stop sequence
here escalates — a graceful group event when the caller allows it,
then a kill of the whole Windows process tree, then a last-resort
kill of the process itself.
"""

from __future__ import annotations

import asyncio
import sys

from gwb.commands.signals import hard_kill, send_graceful

#: Seconds to wait after a graceful stop before escalating.
_GRACEFUL_TIMEOUT_S = 3
#: Seconds to wait for the process to be reaped at the end.
_FINAL_TIMEOUT_S = 5


async def terminate_tree(proc, *, can_signal: bool) -> None:
    """Stop *proc* and everything it spawned.

    *can_signal* is False for daemons (detached processes have no
    console that could receive the graceful event) and whenever the
    caller knows the event would not work; True tries the graceful
    stop first and gives the tree a moment to clean up.  Every wait is
    bounded — termination must never hang the caller.
    """
    if can_signal and send_graceful(proc):
        try:
            await asyncio.wait_for(proc.wait(), _GRACEFUL_TIMEOUT_S)
        except TimeoutError:
            pass
    if proc.returncode is None:
        await _kill_tree(proc)
    if proc.returncode is None:
        hard_kill(proc)
    try:
        await asyncio.wait_for(proc.wait(), _FINAL_TIMEOUT_S)
    except TimeoutError:
        pass


async def _kill_tree(proc) -> None:
    """Kill the process tree rooted at *proc*.

    On Windows, ``taskkill /PID <pid> /T /F`` walks the Windows process
    tree — dependency-free and safe under PyInstaller, which is why
    design §5.3 picked it over Job Objects.  Other platforms have no
    ``taskkill``; they fall back to killing the process itself (the
    graceful stop above already ran when allowed).
    """
    if sys.platform != "win32":
        hard_kill(proc)
        return
    try:
        killer = await asyncio.create_subprocess_exec(
            "taskkill",
            "/PID",
            str(proc.pid),
            "/T",
            "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await killer.wait()
    except (NotImplementedError, OSError):
        # No subprocess support on this event loop, or no taskkill on
        # this machine — the last-resort kill still handles the root.
        pass
