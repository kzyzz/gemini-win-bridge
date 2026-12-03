"""Tests for whole-tree process termination (W-02).

All scenarios use real subprocesses.  Two platform facts shape them:

* MSYS (Git Bash) spawns every exec'ed child through a short-lived
  fork clone, so MSYS grandchildren are *not* part of the Windows
  process tree and ``taskkill /T`` cannot reach them.  Job Objects
  can: every descendant joins the task's job, so the ``sleep 30 &``
  scenario below — the brief's literal one — now passes unskipped.
* PowerShell silently refuses to run as a DETACHED_PROCESS, so the
  daemon scenario uses the brief's original bash command (which works
  detached) rather than PowerShell.
"""

from __future__ import annotations

import asyncio
import subprocess
import time
from pathlib import Path

import pytest

from gwb.commands.runner import (
    find_git_bash,
    resolve_shell,
    start,
    wait,
)
from gwb.commands.terminate import terminate_all, terminate_tree
from gwb.commands.tasks import TaskRegistry
from gwb.config import Config
from gwb.context import make_context
from gwb.single_instance import is_pid_alive


def _skip_without_bash() -> None:
    if find_git_bash() is None:
        pytest.skip("Git Bash is not installed")


def _skip_without_powershell() -> None:
    if resolve_shell("powershell") is None:
        pytest.skip("PowerShell is not installed")


def _bash_tree_cmd(pid_file: Path) -> str:
    """The brief's literal scenario: a background ``sleep`` grandchild.

    The script reports the child's Windows pid through the MSYS
    ``/proc/<pid>/winpid`` pseudo-file, then blocks on ``wait`` —
    exactly the ``sleep 30 &`` shape the design's tree kill must
    survive, including the fork-clone grandchild.
    """
    return (
        "sleep 30 & "
        f"echo $(cat /proc/$!/winpid) > \"{pid_file.as_posix()}\"; wait"
    )


def _powershell_tree_cmd(pid_file: Path) -> str:
    """A PowerShell command that starts a 30 s ping and records its pid.

    The ping is a real grandchild of the PowerShell process (Windows
    keeps the parent link), and PowerShell blocks on ``Wait-Process``
    until the ping exits — mirroring the brief's ``sleep 30 & wait``
    shape with a native process tree.
    """
    return (
        "$p = Start-Process -FilePath ping "
        "-ArgumentList '-n','30','127.0.0.1' -WindowStyle Hidden -PassThru; "
        f"Set-Content -Path '{pid_file.as_posix()}' -Value $p.Id; "
        "Wait-Process -Id $p.Id"
    )


def _child_pids(pid: int) -> list[int]:
    """The Windows pids whose parent is *pid*."""
    exe = resolve_shell("powershell")[0]
    ps = subprocess.run(
        [
            exe,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-CimInstance Win32_Process -Filter "
            f"'ParentProcessId={pid}' | ForEach-Object {{ $_.ProcessId }}",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return [int(x) for x in ps.stdout.split() if x.isdigit()]


async def _read_pid_file(path: Path, timeout_s: float = 20.0) -> int:
    """Poll *path* until the target wrote a grandchild pid into it."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.exists():
            text = path.read_text(encoding="utf-8").lstrip("\ufeff").strip()
            if text:
                return int(text)
        await asyncio.sleep(0.1)
    raise AssertionError(f"pid file {path} never appeared")


async def _wait_until_dead(pid: int, timeout_s: float = 5.0) -> bool:
    """True once *pid* is gone (small grace period for teardown)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not is_pid_alive(pid):
            return True
        await asyncio.sleep(0.1)
    return not is_pid_alive(pid)


async def _wait_for_children(pid: int, timeout_s: float = 20.0) -> int:
    """Poll until *pid* has a live child; return the first child pid."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for child in _child_pids(pid):
            if is_pid_alive(child):
                return child
        await asyncio.sleep(0.2)
    raise AssertionError(f"no child process appeared under pid {pid}")


# --- Tree termination ---------------------------------------------------------


async def test_terminate_tree_kills_grandchild_process(tmp_path):
    _skip_without_powershell()
    reg = TaskRegistry()
    pid_file = tmp_path / "gc.pid"
    task = await start(
        reg, "s1", _powershell_tree_cmd(pid_file), "powershell", False, None
    )

    gc_pid = await _read_pid_file(pid_file)
    assert is_pid_alive(gc_pid)

    task.killed = True
    await terminate_tree(task.proc, can_signal=False, job=task.job)

    assert task.proc.returncode is not None
    assert await _wait_until_dead(gc_pid)
    assert await wait(task, 10000)
    assert task.status == "killed"
    assert task.exit_code is None


async def test_terminate_tree_kills_msys_fork_grandchild(tmp_path):
    """The brief's literal scenario: a job-killed MSYS fork grandchild.

    ``sleep 30 &`` under git-bash leaves the sleep outside the Windows
    process tree (its parent is a dead fork clone), so only the job
    object — assigned at start, before bash could spawn — reaches it.
    """
    _skip_without_bash()
    reg = TaskRegistry()
    pid_file = tmp_path / "gc.pid"
    task = await start(reg, "s1", _bash_tree_cmd(pid_file), "git-bash", False, None)

    gc_pid = await _read_pid_file(pid_file)
    assert is_pid_alive(gc_pid)

    task.killed = True
    await terminate_tree(task.proc, can_signal=False, job=task.job)

    assert task.proc.returncode is not None
    assert await _wait_until_dead(gc_pid)
    assert await wait(task, 10000)
    assert task.status == "killed"
    assert task.exit_code is None


async def test_terminate_tree_kills_daemon_tree(tmp_path):
    _skip_without_bash()
    reg = TaskRegistry()
    # daemon=True adds DETACHED_PROCESS: the process has no console,
    # so the graceful group event would never apply — the job
    # termination must do the whole job (CTRL_BREAK cannot reach a
    # detached task, by design).
    pid_file = tmp_path / "gc.pid"
    task = await start(reg, "s1", _bash_tree_cmd(pid_file), "git-bash", True, None)

    gc_pid = await _read_pid_file(pid_file)
    assert is_pid_alive(gc_pid)

    task.killed = True
    await terminate_tree(task.proc, can_signal=False, job=task.job)

    assert task.proc.returncode is not None
    assert await _wait_until_dead(gc_pid)
    assert await wait(task, 10000)
    assert task.status == "killed"
    assert task.exit_code is None


async def test_terminate_tree_graceful_then_kill():
    """can_signal=True: graceful CTRL_BREAK first, bounded either way.

    ``read v`` keeps bash alive until it is stopped.  When bash reacts
    to CTRL_BREAK the graceful window ends early; when it does not,
    the 3 s window elapses and the job termination cleans up.  Both
    outcomes finish promptly and leave a fully dead tree.
    """
    _skip_without_bash()
    reg = TaskRegistry()
    task = await start(reg, "s1", "read v", "git-bash", False, None)

    assert not await wait(task, 500)

    task.killed = True
    t0 = time.monotonic()
    await terminate_tree(task.proc, can_signal=True, job=task.job)
    elapsed = time.monotonic() - t0

    assert task.proc.returncode is not None
    assert await wait(task, 10000)
    assert task.status == "killed"
    assert task.exit_code is None
    # 3 s graceful window + 3 s job window + bounded teardown; the
    # call must never hang regardless of how bash handled the event.
    assert elapsed < 10


# --- Drain after termination --------------------------------------------------


async def test_kill_lets_the_drain_finish_as_killed():
    _skip_without_bash()
    reg = TaskRegistry()
    # `read` blocks the shell itself; there is no child process, so
    # the drain can only end once the shell has been terminated.
    task = await start(reg, "s1", "read v", "git-bash", False, None)

    assert not await wait(task, 500)

    task.killed = True
    await terminate_tree(task.proc, can_signal=False, job=task.job)

    assert task.proc.returncode is not None
    assert await wait(task, 10000)
    assert task.status == "killed"
    assert task.exit_code is None
    assert reg.get(task.id) is task


# --- Whole-server termination (serve exit, §5.11 step 9) -----------------------


async def test_terminate_all_kills_every_sessions_tasks(tmp_path, monkeypatch):
    """Shutdown kills the running tasks of every session, not just one."""
    _skip_without_bash()
    monkeypatch.setenv("GWB_CONFIG_DIR", str(tmp_path / "cfg"))
    ctx = make_context(Config(workspace=[str(tmp_path)], language="en"))
    tasks = [
        await start(
            ctx.sessions.get(sid).tasks, sid, "sleep 30", "git-bash", False, str(tmp_path)
        )
        for sid in ("sess-a", "sess-b")
    ]
    try:
        await terminate_all(ctx)
        for task in tasks:
            assert task.proc.returncode is not None
            assert await wait(task, 10000)
            assert task.status == "killed"
    finally:
        for task in tasks:
            if task.proc.returncode is None:
                task.killed = True
                await terminate_tree(task.proc, can_signal=False, job=task.job)
