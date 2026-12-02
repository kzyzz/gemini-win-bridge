"""Task records and the per-session task registry.

The runner (Task 11) creates a :class:`Task` for every command it starts
and registers it in the owning session's :class:`TaskRegistry`.  The
registry keeps every running task plus the most recent finished ones so
``manage_task`` and the web console can still inspect them.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Any

from gwb.constants import TASKS_KEEP


def new_id() -> str:
    """A fresh task id: ``"t-"`` followed by six hex characters."""
    return "t-" + secrets.token_hex(3)


@dataclass
class Task:
    """One command execution started by a session.

    ``proc`` is the ``subprocess.Popen``-like object (``None`` only in
    tests); ``reader`` is the asyncio task draining the process output.
    """

    id: str
    session_id: str
    command: str
    daemon: bool
    proc: Any
    started: float
    status: str = "running"
    output: str = ""
    exit_code: int | None = None
    finished: float | None = None
    truncated: bool = False
    killed: bool = False
    summary: str = ""
    reader: Any = None
    #: Windows job object keeping the whole spawn tree killable
    #: (``gwb.commands.job.Job`` or ``None``); see design §5.3.
    job: Any = None


class TaskRegistry:
    """The tasks of one session.

    Finished tasks are pruned so only the most recent ``keep`` remain
    (ordered by ``finished`` ascending); running tasks are always kept.
    """

    def __init__(self, keep: int = TASKS_KEEP) -> None:
        self.keep = keep
        self._tasks: dict[str, Task] = {}

    def add(self, task: Task) -> None:
        """Register *task*, then evict finished tasks beyond ``keep``."""
        self._tasks[task.id] = task
        self._prune()

    def get(self, id: str) -> Task | None:
        """The task with *id*, or ``None`` when unknown."""
        return self._tasks.get(id)

    def running(self) -> list[Task]:
        """All tasks still in the ``"running"`` state."""
        return [t for t in self._tasks.values() if t.status == "running"]

    def all(self) -> list[Task]:
        """Every retained task: the running ones plus recent finished ones.

        ``manage_task list`` shows the whole table, so the registry
        needs this alongside :meth:`running`.
        """
        return list(self._tasks.values())

    def finish(self, task: Task) -> None:
        """Record that *task* completed and prune old finished tasks.

        Timestamps the task when the caller has not set ``finished``
        yet, then evicts the oldest finished tasks beyond ``keep``.
        """
        if task.finished is None:
            task.finished = time.time()
        self._prune()

    def _prune(self) -> None:
        """Keep only the newest ``keep`` finished tasks (by ``finished``)."""
        finished = [t for t in self._tasks.values() if t.finished is not None]
        excess = len(finished) - self.keep
        if excess <= 0:
            return
        finished.sort(key=lambda t: t.finished)
        for task in finished[:excess]:
            del self._tasks[task.id]
