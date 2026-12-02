"""Tests for the single-instance helpers (W-09).

Real subprocesses throughout: the pid-file roundtrip over tmp_path,
and stop scenarios against live python children.  The tree-kill
scenario uses a *native* grandchild (python spawning python): MSYS
fork/exec grandchildren are invisible to ``taskkill /T`` — the
established W-02 finding behind gwb.commands.terminate's Job Objects —
so the promise stop_process actually makes is validated with a
Windows process tree it can walk.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from gwb.single_instance import (
    clear_pid,
    is_pid_alive,
    read_pid,
    stop_process,
    write_pid,
)


def test_is_pid_alive_for_current_process():
    assert is_pid_alive(os.getpid())


def test_is_pid_alive_for_bogus_pid():
    assert not is_pid_alive(99999999)


def test_pid_file_roundtrip(tmp_path: Path):
    path = tmp_path / "server.pid"
    info = {
        "pid": 42,
        "port": 7676,
        "connect": "local",
        "public_url": None,
        "started": 1234.5,
    }
    write_pid(path, info)
    assert read_pid(path) == info


def test_read_pid_missing_and_corrupt(tmp_path: Path):
    assert read_pid(tmp_path / "absent.pid") is None
    path = tmp_path / "server.pid"
    path.write_text("{ not json", encoding="utf-8")
    assert read_pid(path) is None


def test_clear_pid_ignores_missing(tmp_path: Path):
    path = tmp_path / "server.pid"
    clear_pid(path)  # missing: no error
    path.write_text("{}", encoding="utf-8")
    clear_pid(path)
    assert not path.exists()
    clear_pid(path)  # gone again: still no error


def _wait_alive(pid: int, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if is_pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_stop_process_kills_child():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert _wait_alive(proc.pid)
        started = time.monotonic()
        assert stop_process(proc.pid) is True
        assert not is_pid_alive(proc.pid)
        # the brief's bound: gone within the 3 s liveness window
        assert time.monotonic() - started <= 3.5
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)


def test_stop_process_kills_grandchild_tree(tmp_path: Path):
    """A child's own child dies with the ``taskkill /T`` tree walk.

    The child spawns the grandchild and reports its pid through a file
    (one of the brief's out-of-band discovery options), then both
    block.  stop_process must take the whole tree down.
    """
    pid_file = tmp_path / "gc.pid"
    code = (
        "import subprocess, sys, time\n"
        "gc = subprocess.Popen([sys.executable, '-c', "
        "'import time; time.sleep(30)'])\n"
        f"open(r'{pid_file}', 'w').write(str(gc.pid))\n"
        "time.sleep(30)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code])
    gc_pid = None
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if pid_file.exists():
                text = pid_file.read_text(encoding="utf-8").strip()
                if text:
                    gc_pid = int(text)
                    break
            time.sleep(0.1)
        assert gc_pid is not None
        assert is_pid_alive(gc_pid)

        assert stop_process(proc.pid) is True
        assert not is_pid_alive(proc.pid)
        deadline = time.monotonic() + 5
        while is_pid_alive(gc_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not is_pid_alive(gc_pid)
    finally:
        if proc.poll() is None:
            stop_process(proc.pid)
        proc.wait(timeout=10)
        if gc_pid and is_pid_alive(gc_pid):
            stop_process(gc_pid)
