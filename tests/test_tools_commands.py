"""Tests for run_command and manage_task (design §5.3, §5.6).

Every scenario uses real Git Bash subprocesses and goes through
``Dispatcher.call``, so session binding, auditing and error
normalization are exercised along the way.  The whole module skips
when Git Bash is not installed.

Timing note: ``sleep 0.2`` through Git Bash completes in roughly
290-370 ms on this class of machine, inside the clamped 500 ms wait
window with ~130 ms of margin for loaded CI runners; ``sleep 2`` sits
far outside it.  The margins were measured before the assertions
below were written.
"""

from __future__ import annotations

import json
import time

import pytest

from gwb.commands.runner import find_git_bash
from gwb.config import Config
from gwb.context import AppContext
from gwb.files.access import PathGuard
from gwb.runtime.audit import AuditLog
from gwb.runtime.session import SessionStore, bind_session, reset_session
from gwb.security.approvals import Approvals
from gwb.single_instance import is_pid_alive
from gwb.tools.dispatcher import Dispatcher, HANDLERS

if find_git_bash() is None:
    pytest.skip("Git Bash is not installed", allow_module_level=True)


# --- fixtures and helpers -----------------------------------------------------


@pytest.fixture
def ctx(ws, tmp_path):
    """Task 18's fixture plus the command-tool settings.

    ``dangerous_ok=True`` (serve mode) and ``shell="git-bash"``; the
    approval store is live, so the dangerous-command scenarios run the
    real create/approve/consume cycle.
    """
    return AppContext(
        config=Config(
            connect="local",
            listen_port=7676,
            workspace=[str(ws)],
            language="en",
            shell="git-bash",
        ),
        guard=PathGuard([str(ws)], [str(tmp_path / "cfg"), str(ws / ".ssh")]),
        sessions=SessionStore(7200),
        audit=AuditLog(200),
        approvals=Approvals(),
        lang="en",
        dangerous_ok=True,
    )


async def call(ctx, name, **args):
    """Call a tool through the dispatcher; return ``(blocks, is_error)``."""
    return await Dispatcher(ctx, HANDLERS).call(name, args)


async def as_session(sid, ctx, name, **args):
    """Call a tool with session *sid* bound for the duration of the call."""
    token = bind_session(sid)
    try:
        return await call(ctx, name, **args)
    finally:
        reset_session(token)


def payload(blocks):
    """The single text block of a successful call, parsed as JSON."""
    return json.loads(blocks[0]["text"])


def task_of(ctx, sid, task_id):
    """The live task record behind *task_id* in session *sid*."""
    return ctx.sessions.get(sid).tasks.get(task_id)


# --- run_command: allowed commands and waiting --------------------------------


async def test_allowed_command_runs_and_is_audited(ctx):
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="echo ok", toolSummary="echo"
    )
    assert err is False
    data = payload(blocks)
    assert data["status"] == "done"
    assert data["exitCode"] == 0
    assert "ok" in data["output"]
    assert data["truncated"] is False
    assert data["daemon"] is False
    assert ctx.audit.recent()[0]["tool"] == "run_command"


async def test_long_running_task_is_followed_up_with_manage_task(ctx):
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="sleep 2",
        toolSummary="sleep",
        WaitMsBeforeAsync=500,
    )
    assert err is False
    data = payload(blocks)
    assert data["status"] == "running"
    assert data["hint"] == "still running; call manage_task with Action=status"

    started = time.monotonic()
    blocks, err = await as_session(
        "S1", ctx, "manage_task", Action="status", TaskId=data["taskId"]
    )
    assert err is False
    data = payload(blocks)
    assert data["status"] == "done"
    assert data["exitCode"] == 0
    assert time.monotonic() - started <= 3


async def test_wait_ms_is_clamped_to_its_bounds(ctx):
    # 10 ms is clamped up to the 500 ms floor: a 0.2 s sleep then
    # finishes inside the wait window and comes back done, not running.
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="sleep 0.2",
        toolSummary="sleep",
        WaitMsBeforeAsync=10,
    )
    assert err is False
    assert payload(blocks)["status"] == "done"
    # A task longer than the clamped window is still backgrounded.
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="sleep 2",
        toolSummary="sleep",
        WaitMsBeforeAsync=10,
    )
    assert err is False
    data = payload(blocks)
    assert data["status"] == "running"
    assert "hint" in data
    # Leave nothing behind: killing the still-running task through the
    # tool itself also lets its drain finalize inside this event loop.
    blocks, err = await as_session(
        "S1", ctx, "manage_task", Action="kill", TaskId=data["taskId"]
    )
    assert err is False
    assert payload(blocks)["status"] == "killed"
    # Far above the 10 s ceiling: accepted and clamped down, no error.
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="echo ok",
        toolSummary="echo",
        WaitMsBeforeAsync=99999,
    )
    assert err is False
    assert payload(blocks)["status"] == "done"


# --- run_command: daemons, stdin and kill -------------------------------------


async def test_daemon_returns_immediately_and_can_be_killed(ctx):
    # A finished task first, so the list's running-first order shows.
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="echo ok", toolSummary="echo"
    )
    assert err is False

    started = time.monotonic()
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="sleep 30",
        toolSummary="long sleeper",
        IsDaemon=True,
    )
    assert err is False
    assert time.monotonic() - started < 5  # no 30 s wait happened
    data = payload(blocks)
    assert data["status"] == "running"
    assert data["daemon"] is True
    tid = data["taskId"]

    blocks, err = await as_session("S1", ctx, "manage_task", Action="list")
    assert err is False
    rows = json.loads(blocks[0]["text"])
    by_id = {row["taskId"]: row for row in rows}
    assert by_id[tid]["daemon"] is True
    assert by_id[tid]["status"] == "running"
    assert by_id[tid]["summary"] == "long sleeper"
    assert by_id[tid]["command"] == "sleep 30"
    assert rows[0]["taskId"] == tid  # running tasks come first

    pid = task_of(ctx, "S1", tid).proc.pid
    blocks, err = await as_session("S1", ctx, "manage_task", Action="kill", TaskId=tid)
    assert err is False
    assert payload(blocks)["status"] == "killed"
    assert is_pid_alive(pid) is False

    # The killed task is listed with its final status.
    blocks, err = await as_session("S1", ctx, "manage_task", Action="list")
    assert err is False
    rows = json.loads(blocks[0]["text"])
    assert rows[0]["taskId"] == tid
    assert rows[0]["status"] == "killed"


async def test_send_input_feeds_a_running_task(ctx):
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="read v; echo got:$v",
        toolSummary="read",
        WaitMsBeforeAsync=500,
    )
    assert err is False
    data = payload(blocks)
    assert data["status"] == "running"
    tid = data["taskId"]

    blocks, err = await as_session(
        "S1", ctx, "manage_task", Action="send_input", TaskId=tid, Input="hi"
    )
    assert err is False
    assert json.loads(blocks[0]["text"]) == {"ok": True}

    blocks, err = await as_session("S1", ctx, "manage_task", Action="status", TaskId=tid)
    assert err is False
    data = payload(blocks)
    assert data["status"] == "done"
    assert "got:hi" in data["output"]


# --- the dangerous-command approval flow --------------------------------------


async def test_dangerous_command_approval_flow(ctx, ws):
    # First call: rejected with the /web address, and an approval is
    # created for exactly this command.
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="rm -rf build", toolSummary="clean"
    )
    assert err is True
    assert "/web" in blocks[0]["text"]
    pending = ctx.approvals.pending()
    assert len(pending) == 1
    assert pending[0].command == "rm -rf build"

    # Confirm=true without an approved approval changes nothing.
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="rm -rf build",
        toolSummary="clean",
        Confirm=True,
    )
    assert err is True
    assert "No valid approval" in blocks[0]["text"]
    blocks, err = await as_session("S1", ctx, "manage_task", Action="list")
    assert err is False
    assert blocks[0]["text"] == "[]"  # nothing was ever started

    # Approve, retry: the exact command now executes.  rm prints
    # nothing on success, so the proof it ran is the seeded directory
    # being gone (measured: `bash -c "rm -rf build"` is silent).
    build = ws / "build"
    build.mkdir()
    (build / "keep.txt").write_text("x", encoding="utf-8")
    ctx.approvals.approve(pending[0].id)
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="rm -rf build",
        toolSummary="clean",
        Confirm=True,
    )
    assert err is False
    data = payload(blocks)
    assert data["status"] == "done"
    assert data["exitCode"] == 0
    assert not build.exists()

    # The consumption was one-time: the same retry is rejected again.
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="rm -rf build",
        toolSummary="clean",
        Confirm=True,
    )
    assert err is True
    assert "No valid approval" in blocks[0]["text"]
    # Following that rejection's instruction — retry without Confirm —
    # creates a fresh approval for the owner to approve.
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="rm -rf build", toolSummary="clean"
    )
    assert err is True
    assert "/web" in blocks[0]["text"]
    assert len(ctx.approvals.pending()) == 1


async def test_stdio_mode_never_allows_dangerous_commands(ctx):
    ctx.dangerous_ok = False
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="rm -rf build", toolSummary="clean"
    )
    assert err is True
    assert "stdio" in blocks[0]["text"]
    assert "'gwb serve'" in blocks[0]["text"]
    assert ctx.approvals.pending() == []
    # Confirm=true cannot bypass the stdio lockout either.
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="rm -rf build",
        toolSummary="clean",
        Confirm=True,
    )
    assert err is True
    assert "stdio" in blocks[0]["text"]
    # Nothing was started and nothing is pending.
    blocks, err = await as_session("S1", ctx, "manage_task", Action="list")
    assert err is False
    assert blocks[0]["text"] == "[]"


# --- argument validation --------------------------------------------------------


async def test_missing_required_arguments(ctx):
    blocks, err = await call(ctx, "run_command", CommandLine="echo ok")
    assert err is True
    assert "toolSummary" in blocks[0]["text"]
    blocks, err = await call(ctx, "run_command", toolSummary="echo")
    assert err is True
    assert "CommandLine" in blocks[0]["text"]
    # Required also means non-empty.
    blocks, err = await call(ctx, "run_command", CommandLine="", toolSummary="")
    assert err is True
    assert "CommandLine" in blocks[0]["text"]


async def test_unusable_shell_and_missing_workspace_are_errors(ctx, tmp_path, monkeypatch):
    monkeypatch.setattr("gwb.commands.runner.resolve_shell", lambda shell: None)
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="echo ok", toolSummary="echo"
    )
    assert err is True
    assert "shell git-bash is not installed" in blocks[0]["text"]

    monkeypatch.undo()
    ctx.config.workspace = [str(tmp_path / "gone")]
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="echo ok", toolSummary="echo"
    )
    assert err is True
    assert "no workspace root exists" in blocks[0]["text"]


# --- manage_task: actions, scoping and errors -----------------------------------


async def test_manage_task_rejects_bad_action_and_foreign_tasks(ctx):
    ctx.config.session_claims = "strict"
    blocks, err = await as_session("S1", ctx, "manage_task", Action="bogus")
    assert err is True
    assert "Action" in blocks[0]["text"]
    blocks, err = await call(ctx, "manage_task")
    assert err is True
    assert "Action" in blocks[0]["text"]

    blocks, err = await as_session(
        "S1", ctx, "manage_task", Action="status", TaskId="t-nope"
    )
    assert err is True
    assert "unknown taskId" in blocks[0]["text"]

    # A real task of S1 stays invisible to S2.
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="echo ok", toolSummary="echo"
    )
    tid = payload(blocks)["taskId"]
    blocks, err = await as_session("S2", ctx, "manage_task", Action="status", TaskId=tid)
    assert err is True
    assert "unknown taskId" in blocks[0]["text"]
    # ...while S1 itself can still see it.
    blocks, err = await as_session("S1", ctx, "manage_task", Action="status", TaskId=tid)
    assert err is False
    assert payload(blocks)["status"] == "done"


async def test_kill_and_send_input_need_a_running_task(ctx):
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="echo ok", toolSummary="echo"
    )
    tid = payload(blocks)["taskId"]

    blocks, err = await as_session("S1", ctx, "manage_task", Action="kill", TaskId=tid)
    assert err is True
    assert "task is not running" in blocks[0]["text"]
    blocks, err = await as_session(
        "S1", ctx, "manage_task", Action="send_input", TaskId=tid, Input="x"
    )
    assert err is True
    assert "task is not running" in blocks[0]["text"]

    # A running task still requires Input.
    blocks, err = await as_session(
        "S1",
        ctx,
        "run_command",
        CommandLine="sleep 2",
        toolSummary="sleep",
        WaitMsBeforeAsync=500,
    )
    tid = payload(blocks)["taskId"]
    blocks, err = await as_session(
        "S1", ctx, "manage_task", Action="send_input", TaskId=tid
    )
    assert err is True
    assert "Input is required" in blocks[0]["text"]
    # Kill the still-running task so no process or drain outlives the test.
    blocks, err = await as_session("S1", ctx, "manage_task", Action="kill", TaskId=tid)
    assert err is False
    assert payload(blocks)["status"] == "killed"


async def test_dangerous_command_triggers_toast_hook(ctx, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "gwb.tools.command_tools.notify_approval",
        lambda aid, cmd, url, **kw: calls.append((aid, cmd, url)),
    )
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="rm -rf tmp", toolSummary="clean"
    )
    assert err is True
    assert len(calls) == 1
    assert calls[0][1] == "rm -rf tmp"
    assert calls[0][2] == ctx.web_base

    from gwb.web.notify import build_toast_script

    script = build_toast_script("id1", "echo 'hi' & <test>", "http://127.0.0.1:7676/web")
    assert "id1" in script
    assert "&lt;test&gt;" in script
    assert "&#x27;hi&#x27;" in script


async def test_permission_modes_control_command_approval(ctx, ws):
    # review: even safe commands require /web approval
    ctx.config.permission_mode = "review"
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="echo hi", toolSummary="echo"
    )
    assert err is True
    assert len(ctx.approvals.pending()) == 1
    aid = ctx.approvals.pending()[0].id
    ctx.approvals.approve(aid)
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="echo hi", toolSummary="echo", Confirm=True
    )
    assert err is False
    assert payload(blocks)["exitCode"] == 0

    # auto: bounded workspace delete runs without approval, outside delete still blocked
    ctx.config.permission_mode = "auto"
    victim = ws / "scratch.txt"
    victim.write_text("bye", encoding="utf-8")
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="rm scratch.txt", toolSummary="clean"
    )
    assert err is False
    assert not victim.exists()

    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="rm -rf /tmp/outside", toolSummary="bad"
    )
    assert err is True

    # turbo: skips dangerous-command approval prompt
    ctx.config.permission_mode = "turbo"
    blocks, err = await as_session(
        "S1", ctx, "run_command", CommandLine="rm -rf nonexistent_dir", toolSummary="turbo"
    )
    assert err is False
