"""Tests for the runtime layer: claims, audit log, sessions, task registry."""

from __future__ import annotations

import json
import time

from gwb.commands.tasks import Task, TaskRegistry, new_id
from gwb.constants import AUDIT_ARG_CHARS, AUDIT_OUT_CHARS, TASKS_KEEP
from gwb.files.paths import resolve_real
from gwb.runtime.audit import AuditLog
from gwb.runtime.claims import Claims
from gwb.runtime.session import (
    Session,
    SessionStore,
    bind_session,
    current_session_id,
    reset_session,
)


# --- Claims -----------------------------------------------------------------


def test_claims_conflict_matches_equal_ancestor_descendant(ws):
    src = ws / "src"
    src.mkdir()
    app = str(src / "app.py")

    claims = Claims()
    claims.claim(app)
    # Claimed paths are stored in resolve_real form.
    assert claims.paths == {resolve_real(app)}

    # The same file in any casing conflicts (equality is case-insensitive).
    assert claims.conflict(app)
    assert claims.conflict(app.upper())

    # Any ancestor conflicts: the parent directory and above (design
    # §5.7 — an operation on an ancestor reaches the claimed path).
    assert claims.conflict(str(src))
    assert claims.conflict(str(ws))

    # Any descendant conflicts: a path below the claimed one.
    assert claims.conflict(app + "\\child.txt")

    # Unrelated siblings never conflict — not even one sharing the
    # claimed file's name prefix ("app.py.bak" is a separate file).
    assert not claims.conflict(str(ws / "other.py"))
    assert not claims.conflict(str(src / "app.py.bak"))


def test_claims_directory_claim_covers_contents(ws):
    claims = Claims()
    claims.claim(str(ws / "src"))

    assert claims.conflict(str(ws / "src" / "a" / "b.txt"))
    assert claims.conflict(str(ws / "src"))
    assert not claims.conflict(str(ws / "elsewhere.txt"))


def test_claims_reclaim_is_idempotent(ws):
    claims = Claims()
    claims.claim(str(ws / "a.txt"))
    claims.claim(str(ws / "a.txt").upper())

    assert len(claims.paths) == 1


def test_claims_empty_set_never_conflicts(ws):
    assert not Claims().conflict(str(ws))


# --- Audit log ---------------------------------------------------------------


def test_audit_log_keeps_only_max_entries():
    log = AuditLog(5)
    for i in range(8):
        log.add(f"sess-{i}", "read_file", {"i": i}, True, "ok")

    entries = log.recent()
    assert len(entries) == 5
    # Newest last: the last five of the eight calls survived.
    assert [e["session"] for e in entries] == [f"sess-{i}" for i in range(3, 8)]


def test_audit_log_entry_shape_and_truncation():
    log = AuditLog(10)
    args = {"path": "x" * 4000}
    log.add("s1", "write_file", args, False, "y" * 3000)

    entry = log.recent()[-1]
    assert {"ts", "iso", "event", "session", "logical_session", "tool", "args", "ok", "reason", "workspace", "result"} <= set(entry)
    assert isinstance(entry["ts"], float)
    assert entry["session"] == "s1"
    assert entry["tool"] == "write_file"
    assert entry["ok"] is False
    assert entry["args"] == json.dumps(args, default=str)[:AUDIT_ARG_CHARS]
    assert len(entry["args"]) == AUDIT_ARG_CHARS
    assert entry["result"] == "y" * AUDIT_OUT_CHARS
    assert len(entry["result"]) == AUDIT_OUT_CHARS


def test_audit_log_serializes_non_json_values():
    log = AuditLog(2)
    log.add("s", "run_command", {"obj": object()}, True, 42)

    entry = log.recent()[-1]
    # Non-JSON args fall back to str(); results are coerced with str().
    assert "object at 0x" in entry["args"]
    assert entry["result"] == "42"


def test_audit_log_recent_limits_and_order():
    log = AuditLog(100)
    for i in range(3):
        log.add(f"s{i}", "t", {"i": i}, True, i)

    assert [e["session"] for e in log.recent(2)] == ["s1", "s2"]
    assert [e["session"] for e in log.recent()] == ["s0", "s1", "s2"]
    assert log.recent(0) == []


# --- Sessions ----------------------------------------------------------------


def test_session_store_get_creates_and_refreshes():
    store = SessionStore(7200)
    a = store.get("A")

    assert isinstance(a, Session)
    assert a.id == "A"
    assert store.get("A") is a
    assert [s.id for s in store.all()] == ["A"]

    a.last_active = 1000.0
    store.get("A")
    assert a.last_active > 1000.0


def test_session_store_touch_refreshes_and_creates():
    store = SessionStore(7200)
    a = store.get("A")

    a.last_active = 1000.0
    store.touch("A")
    assert a.last_active > 1000.0

    store.touch("B")
    assert [s.id for s in store.all()] == ["A", "B"]


def test_session_default_state_is_per_instance():
    first = Session(id="S1")
    second = Session(id="S2")

    assert isinstance(first.claims, Claims)
    assert first.claims.paths == set()
    assert isinstance(first.tasks, TaskRegistry)
    assert first.tasks.keep == TASKS_KEEP
    assert time.time() - first.last_active < 60

    assert first.claims is not second.claims
    assert first.tasks is not second.tasks


def test_session_store_cleanup_removes_idle_sessions():
    store = SessionStore(7200)
    now = time.time()
    store.get("A")
    store.get("B")

    assert store.cleanup(now + 7201) == 2
    assert store.all() == []


def test_session_store_cleanup_uses_now_and_is_busy():
    store = SessionStore(7200)
    now = time.time()
    store.get("C")

    # Not idle yet: nothing removed even when never busy.
    assert store.cleanup(now + 100, is_busy=lambda s: False) == 0
    assert [s.id for s in store.all()] == ["C"]

    # Idle but busy: kept.
    assert store.cleanup(now + 8000, is_busy=lambda s: True) == 0
    assert [s.id for s in store.all()] == ["C"]


def test_session_store_cleanup_spares_busy_removes_idle():
    store = SessionStore(100)
    store.get("A")
    store.get("B")

    assert store.cleanup(time.time() + 200, is_busy=lambda s: s.id == "B") == 1
    assert [s.id for s in store.all()] == ["B"]


def test_session_store_cleanup_keeps_active_sessions():
    store = SessionStore(100)
    store.get("A")

    assert store.cleanup(time.time()) == 0


# --- Session context variable ------------------------------------------------


def test_bind_and_reset_session_roundtrip():
    assert current_session_id() == "stateless"

    tok = bind_session("sess-1")
    try:
        assert current_session_id() == "sess-1"
    finally:
        reset_session(tok)

    assert current_session_id() == "stateless"


def test_bind_session_nests_and_unwinds():
    outer = bind_session("outer")
    try:
        inner = bind_session("inner")
        try:
            assert current_session_id() == "inner"
        finally:
            reset_session(inner)
        assert current_session_id() == "outer"
    finally:
        reset_session(outer)

    assert current_session_id() == "stateless"


# --- Task registry -----------------------------------------------------------


def _task(num: int, status: str = "running", finished: float | None = None) -> Task:
    return Task(
        id=f"t-{num}",
        session_id="s",
        command="echo",
        daemon=False,
        proc=None,
        started=float(num),
        status=status,
        finished=finished,
    )


def test_task_registry_prunes_to_newest_finished():
    reg = TaskRegistry(keep=2)
    for i in range(5):
        reg.add(_task(i, status="done", finished=float(i)))

    assert reg.get("t-0") is None
    assert reg.get("t-1") is None
    assert reg.get("t-2") is None
    assert reg.get("t-3") is not None
    assert reg.get("t-4") is not None


def test_task_registry_get_unknown_returns_none():
    assert TaskRegistry().get("t-unknown") is None


def test_task_registry_defaults_to_tasks_keep():
    assert TaskRegistry().keep == TASKS_KEEP


def test_task_registry_running_and_finish():
    reg = TaskRegistry(keep=1)
    t1 = _task(1)
    t2 = _task(2)
    reg.add(t1)
    reg.add(t2)

    assert reg.running() == [t1, t2]

    t1.status = "done"
    t1.exit_code = 0
    t1.finished = 10.0
    reg.finish(t1)
    assert reg.running() == [t2]

    t2.status = "failed"
    t2.exit_code = 1
    t2.finished = 20.0
    reg.finish(t2)
    assert reg.running() == []
    # keep=1: only the newest finished task survives.
    assert reg.get(t1.id) is None
    assert reg.get(t2.id) is not None


def test_task_registry_finish_timestamps_unstamped_tasks():
    reg = TaskRegistry()
    t = _task(1)
    reg.add(t)

    before = time.time()
    reg.finish(t)
    assert t.finished is not None
    assert t.finished >= before


def test_task_registry_never_prunes_running_tasks():
    reg = TaskRegistry(keep=2)
    for i in range(5):
        reg.add(_task(i))

    assert len(reg.running()) == 5


def test_new_ids_are_unique_and_prefixed():
    a, b = new_id(), new_id()
    assert a != b
    assert a.startswith("t-")
    assert len(a) == len("t-") + 6


def test_task_accepts_summary_and_defaults_to_empty():
    assert Task(
        id="t-1",
        session_id="s",
        command="echo",
        daemon=False,
        proc=None,
        started=1.0,
    ).summary == ""
