"""Login throttling for the /web console (design §5.9).

Password guessing is throttled per client address: ``max_fail`` failures
inside a 60 s window lock the address out for ``lock_s`` seconds.  The
state is one plain dict, so the throttle lives and dies with the
process — a restart clears it, which is acceptable because the lock
only ever buys time against an online guesser, never against an
offline attack on auth.json.
"""

from __future__ import annotations

import math
import time

#: Seconds a failure count stays meaningful before it expires.
_WINDOW_S = 60


class LoginThrottle:
    """Per-key failure counter with an expiry-based lockout.

    ``_fails[key]`` is a ``(count, anchor)`` pair: while counting,
    *anchor* is the start of the 60 s window; once *count* reaches
    ``max_fail`` the anchor becomes the ``locked_until`` deadline
    (``now + lock_s``) and :meth:`is_locked` reports the seconds left
    until it passes.
    """

    def __init__(self, max_fail: int = 5, lock_s: int = 60) -> None:
        self.max_fail = max_fail
        self.lock_s = lock_s
        self._fails: dict[str, tuple[int, float]] = {}

    def is_locked(self, key: str, now: float | None = None) -> int:
        """Seconds *key* stays locked; 0 when it may try again.

        A count whose window has elapsed, or a lock whose deadline has
        passed, is cleared here so the next failure starts fresh.
        """
        now = time.time() if now is None else now
        entry = self._fails.get(key)
        if entry is None:
            return 0
        count, anchor = entry
        if count < self.max_fail:
            if now - anchor >= _WINDOW_S:
                del self._fails[key]
            return 0
        # Locked: the anchor is the locked_until deadline set by the
        # failure that reached max_fail.
        remaining = anchor - now
        if remaining <= 0:
            del self._fails[key]
            return 0
        return max(1, math.ceil(remaining))

    def record_failure(self, key: str, now: float | None = None) -> None:
        """Count one failed attempt for *key*.

        The count accumulates inside the 60 s window; reaching
        ``max_fail`` records ``locked_until = now + lock_s``.  Failures
        while already locked change nothing — the deadline set by the
        triggering failure stands.
        """
        now = time.time() if now is None else now
        entry = self._fails.get(key)
        if entry is None or now - entry[1] >= _WINDOW_S:
            self._fails[key] = (1, now)
            return
        count, anchor = entry
        if count >= self.max_fail:
            return
        count += 1
        if count >= self.max_fail:
            self._fails[key] = (count, now + self.lock_s)
        else:
            self._fails[key] = (count, anchor)

    def reset(self, key: str) -> None:
        """Forget *key*'s failures — a successful login calls this."""
        self._fails.pop(key, None)
