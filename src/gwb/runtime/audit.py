"""Audit log of tool invocations and lifecycle events (memory + JSONL)."""

from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from gwb.constants import (
    AUDIT_ARG_CHARS,
    AUDIT_FILE_MAX_BYTES,
    AUDIT_OUT_CHARS,
    AUDIT_RETENTION_DAYS,
    IDLE_STALE_WARN_S,
)

_AUDIT_FILE_RE = re.compile(r"^audit-(\d{8})(?:-(\d+))?\.jsonl$")
_REDACT_BODY_KEYS = frozenset(
    {"content", "newtext", "replacement", "target", "text", "patches", "code"}
)
_REDACT_SECRET_KEYS = frozenset(
    {"password", "token", "secret", "api_key", "apikey", "authorization"}
)


class AuditLog:
    """Rolling in-memory log paired with daily rotating JSONL files on disk."""

    def __init__(
        self,
        max_entries: int,
        *,
        audit_dir: Path | None = None,
        retention_days: int = AUDIT_RETENTION_DAYS,
        max_file_bytes: int = AUDIT_FILE_MAX_BYTES,
    ) -> None:
        self._entries: deque[dict[str, Any]] = deque(maxlen=max_entries)
        self._audit_dir = audit_dir
        self._retention_days = max(1, retention_days)
        self._max_file_bytes = max(1024, max_file_bytes)
        self._lock = threading.Lock()
        self.persist_error: str | None = None
        if self._audit_dir is not None:
            self._cleanup_expired()

    def add(
        self,
        session_id: str,
        tool: str,
        args: Any,
        ok: bool,
        result: Any,
        *,
        event: str = "tool_call",
        reason: str | None = None,
        workspace: str | None = None,
        logical_session: str | None = None,
    ) -> None:
        """Append one entry to memory and (when configured) to the disk JSONL."""
        now = time.time()
        dt = datetime.fromtimestamp(now).astimezone()
        entry: dict[str, Any] = {
            "ts": now,
            "iso": dt.isoformat(timespec="seconds"),
            "event": event,
            "tool": tool,
            "ok": ok,
            "reason": reason,
            "workspace": workspace,
            "session": session_id,
            "logical_session": logical_session,
            "args": _clip(json.dumps(_sanitize_args(args), default=str), AUDIT_ARG_CHARS),
            "result": _clip(str(result), AUDIT_OUT_CHARS),
        }
        with self._lock:
            self._entries.append(entry)
            if self._audit_dir is not None:
                self._write_disk_entry(entry, dt)

    def recent(self, n: int = 50) -> list[dict[str, Any]]:
        """The newest *n* in-memory entries, oldest first and newest last."""
        if n <= 0:
            return []
        with self._lock:
            return list(self._entries)[-n:]

    def available_dates(self) -> list[str]:
        """Return ``YYYY-MM-DD`` strings for existing audit files, newest first."""
        if self._audit_dir is None or not self._audit_dir.exists():
            return []
        dates: set[str] = set()
        try:
            for p in self._audit_dir.iterdir():
                m = _AUDIT_FILE_RE.match(p.name)
                if m:
                    raw = m.group(1)
                    dates.add(f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}")
        except OSError:
            return []
        return sorted(dates, reverse=True)

    def query_disk(
        self,
        *,
        date_str: str | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Read persisted audit entries filtered by date (``YYYY-MM-DD``) and time."""
        if self._audit_dir is None or not self._audit_dir.exists():
            return []
        compact = date_str.replace("-", "") if date_str else None
        files: list[tuple[str, int, Path]] = []
        try:
            for p in self._audit_dir.iterdir():
                m = _AUDIT_FILE_RE.match(p.name)
                if not m:
                    continue
                d_part, idx_part = m.group(1), int(m.group(2) or 0)
                if compact and d_part != compact:
                    continue
                files.append((d_part, idx_part, p))
        except OSError:
            return []
        files.sort(key=lambda item: (item[0], item[1]))
        matched: list[dict[str, Any]] = []
        for _, _, path in files:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = item.get("ts")
                if not isinstance(ts, (int, float)):
                    continue
                if start_ts is not None and ts < start_ts:
                    continue
                if end_ts is not None and ts > end_ts:
                    continue
                matched.append(item)
        if limit > 0 and len(matched) > limit:
            return matched[-limit:]
        return matched

    def connection_freshness(self, now: float | None = None) -> dict[str, Any]:
        """Return latest ``initialize`` and ``tool_call`` timestamps plus stale flag."""
        ref = time.time() if now is None else now
        last_init: float | None = None
        last_call: float | None = None
        with self._lock:
            entries = list(self._entries)
        if not entries and self._audit_dir is not None:
            entries = self.query_disk(limit=200)
        for item in entries:
            ts = item.get("ts")
            if not isinstance(ts, (int, float)):
                continue
            ev = item.get("event") or ("initialize" if item.get("tool") == "initialize" else "tool_call")
            if ev == "initialize":
                if last_init is None or ts > last_init:
                    last_init = float(ts)
            elif ev in ("tool_call", "claim_conflict"):
                if last_call is None or ts > last_call:
                    last_call = float(ts)
        latest = max(
            (t for t in (last_init, last_call) if t is not None),
            default=None,
        )
        stale = latest is not None and (ref - latest) > IDLE_STALE_WARN_S
        return {
            "last_initialize_ts": last_init,
            "last_call_ts": last_call,
            "idle_seconds": (ref - latest) if latest is not None else None,
            "stale": stale,
        }

    def doctor_summary(
        self, hours: int = 24, *, now: float | None = None
    ) -> dict[str, Any]:
        """Summarize recent 24h initialize/tool intervals from disk audit."""
        ref = time.time() if now is None else now
        cutoff = ref - hours * 3600
        entries = self.query_disk(start_ts=cutoff, end_ts=ref, limit=0)
        init_count = 0
        call_count = 0
        orphan_inits = 0
        gaps_over_30m = 0
        prev_ts: float | None = None
        pending_init = False
        for item in entries:
            ts = item.get("ts")
            if not isinstance(ts, (int, float)):
                continue
            if prev_ts is not None and (ts - prev_ts) > IDLE_STALE_WARN_S:
                gaps_over_30m += 1
            prev_ts = float(ts)
            ev = item.get("event") or ("initialize" if item.get("tool") == "initialize" else "tool_call")
            if ev == "initialize":
                init_count += 1
                if pending_init:
                    orphan_inits += 1
                pending_init = True
            elif ev in ("tool_call", "claim_conflict"):
                call_count += 1
                pending_init = False
        if pending_init:
            orphan_inits += 1
        return {
            "initialize_count": init_count,
            "tool_call_count": call_count,
            "orphan_init_count": orphan_inits,
            "idle_gaps_over_30m": gaps_over_30m,
        }

    def _target_file(self, dt: datetime) -> Path:
        assert self._audit_dir is not None
        day = dt.strftime("%Y%m%d")
        base = self._audit_dir / f"audit-{day}.jsonl"
        if not base.exists() or base.stat().st_size < self._max_file_bytes:
            return base
        idx = 1
        while True:
            candidate = self._audit_dir / f"audit-{day}-{idx}.jsonl"
            if not candidate.exists() or candidate.stat().st_size < self._max_file_bytes:
                return candidate
            idx += 1

    def _write_disk_entry(self, entry: dict[str, Any], dt: datetime) -> None:
        assert self._audit_dir is not None
        try:
            self._audit_dir.mkdir(parents=True, exist_ok=True)
            target = self._target_file(dt)
            line = json.dumps(entry, ensure_ascii=False, default=str) + "\n"
            with target.open("a", encoding="utf-8") as fh:
                fh.write(line)
            self.persist_error = None
        except OSError as exc:
            self.persist_error = f"{type(exc).__name__}: {exc}"

    def _cleanup_expired(self, now: float | None = None) -> int:
        """Delete audit files older than ``retention_days``. Never raises."""
        if self._audit_dir is None or not self._audit_dir.exists():
            return 0
        ref = datetime.fromtimestamp(now if now is not None else time.time()).astimezone()
        cutoff = (ref - timedelta(days=self._retention_days)).strftime("%Y%m%d")
        removed = 0
        try:
            for p in list(self._audit_dir.iterdir()):
                m = _AUDIT_FILE_RE.match(p.name)
                if m and m.group(1) < cutoff:
                    try:
                        p.unlink()
                        removed += 1
                    except OSError as exc:
                        self.persist_error = f"{type(exc).__name__}: {exc}"
        except OSError as exc:
            self.persist_error = f"{type(exc).__name__}: {exc}"
        return removed


def _sanitize_args(args: Any) -> Any:
    """Strip large file bodies and secret-like fields before logging."""
    if not isinstance(args, dict):
        return args
    out: dict[str, Any] = {}
    for k, v in args.items():
        low = str(k).lower()
        if low in _REDACT_SECRET_KEYS:
            out[k] = "<redacted>"
        elif low in _REDACT_BODY_KEYS:
            if isinstance(v, str):
                out[k] = f"<len={len(v)}>"
            elif isinstance(v, list):
                out[k] = f"<items={len(v)}>"
            else:
                out[k] = "<omitted>"
        else:
            out[k] = v
    return out


def _clip(text: str, limit: int) -> str:
    """Cut *text* down to at most *limit* characters."""
    return text if len(text) <= limit else text[:limit]
