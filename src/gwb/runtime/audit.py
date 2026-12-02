"""In-memory audit log of tool invocations."""

from __future__ import annotations

import json
import time
from collections import deque
from typing import Any

from gwb.constants import AUDIT_ARG_CHARS, AUDIT_OUT_CHARS


class AuditLog:
    """Rolling log of the most recent tool calls, newest last."""

    def __init__(self, max_entries: int) -> None:
        self._entries: deque[dict[str, Any]] = deque(maxlen=max_entries)

    def add(
        self, session_id: str, tool: str, args: Any, ok: bool, result: Any
    ) -> None:
        """Append one entry.

        ``args`` is serialized with ``json.dumps(..., default=str)`` and
        clipped to ``AUDIT_ARG_CHARS``; ``result`` is coerced with
        ``str()`` and clipped to ``AUDIT_OUT_CHARS``.
        """
        self._entries.append(
            {
                "ts": time.time(),
                "session": session_id,
                "tool": tool,
                "args": _clip(json.dumps(args, default=str), AUDIT_ARG_CHARS),
                "ok": ok,
                "result": _clip(str(result), AUDIT_OUT_CHARS),
            }
        )

    def recent(self, n: int = 50) -> list[dict[str, Any]]:
        """The newest *n* entries, oldest first and newest last."""
        if n <= 0:
            return []
        return list(self._entries)[-n:]


def _clip(text: str, limit: int) -> str:
    """Cut *text* down to at most *limit* characters."""
    return text if len(text) <= limit else text[:limit]
