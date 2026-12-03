#!/usr/bin/env python3
"""Smoke-test the frozen gwb.exe: the seven steps from the packaging brief.

Usage::

    uv run python scripts/smoke_exe.py dist/gwb.exe

Every step runs the exe with ``GWB_CONFIG_DIR`` pointed into a fresh
temporary directory, so a smoke run never touches a real configuration:

1. ``--help`` exits 0 and mentions ``serve``, ``stdio`` and ``init``.
2. ``init --workspace ... --connect local --language en --yes`` exits 0,
   writes config.json and prints the MCP URL (``/mcp``).
3. ``doctor`` exits 0 and reports ``OK``.
4. stdio handshake: ``initialize`` names ``gemini-win-bridge``;
   ``tools/list`` offers ``execute``.
5. Code Mode: ``tools/call`` ``execute`` with ``print(6*7)`` ends up
   reporting ``[line 1] 42`` — the frozen worker re-executed the exe
   itself (``--code-mode-worker``); stdin EOF ends the process.
6. ``serve`` writes server.pid within 20 s, answers ``/healthz`` with
   ``ok``, and dies under ``gwb stop``.
7. ``status`` then exits 1 with ``not running``.

Each step prints ``ok`` or ``FAIL``; the first failing step prints its
output (truncated) and the script exits 1.  All green → exit 0.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

#: One-file exe boots by extracting itself to a temp dir; slow disks and
#: loaded CI runners get generous budgets for every plain CLI step.
_BOOT_TIMEOUT_S = 120.0
#: Per-response budget for the stdio JSON-RPC exchange.
_RPC_TIMEOUT_S = 60.0
#: server.pid must appear within 20 s of ``serve`` (the brief's limit).
_PID_TIMEOUT_S = 20.0
#: /healthz must answer within 15 s of the pid file appearing.
_HEALTH_TIMEOUT_S = 15.0
#: After stdin EOF the stdio server must exit within this many seconds.
_STDIO_EXIT_S = 5.0
#: Ceiling for the Code Mode outcome: the worker re-bootstraps the whole
#: one-file exe, so the first poll responses may legitimately lag.
_CODEMODE_DEADLINE_S = 90.0
#: A running `serve` gets this long to die after `gwb stop`.
_STOP_EXIT_S = 15.0
#: Characters of step output shown when a step fails.
_FAIL_OUTPUT_CHARS = 2000


class StepFailed(Exception):
    """A smoke step failed; the args carry the diagnostic output."""

    def __init__(self, step: str, why: str, out: str = "", err: str = ""):
        self.step = step
        self.why = why
        self.out = out[-_FAIL_OUTPUT_CHARS:]
        self.err = err[-_FAIL_OUTPUT_CHARS:]
        super().__init__(f"{step}: {why}")


def _run(argv: list, env: dict, timeout: float) -> tuple:
    """Run a plain CLI step; ``(rc, stdout, stderr)``."""
    return subprocess.run(
        [str(a) for a in argv],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )


def _trunc(text: str) -> str:
    return text[-_FAIL_OUTPUT_CHARS:]


class _LineReader:
    """Reads raw lines off a pipe in a daemon thread; get() can time out."""

    def __init__(self, stream):
        self._lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, args=(stream,), daemon=True).start()

    def _pump(self, stream) -> None:
        for line in stream:
            self._lines.put(line)

    def readline(self, timeout: float):
        """The next line, or None once *timeout* seconds have passed."""
        try:
            return self._lines.get(timeout=timeout)
        except queue.Empty:
            return None


def _drain(stream, into: list) -> None:
    """Collect a stderr pipe into a list for failure diagnostics."""
    for line in stream:
        into.append(line.decode("utf-8", "replace"))


def _send(proc: subprocess.Popen, message: dict) -> None:
    """One JSON-RPC line into the stdio server's stdin."""
    proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
    proc.stdin.flush()


def _recv(reader: _LineReader, want_id: int, timeout: float):
    """The response line for request *want_id*; None on timeout/EOF."""
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        line = reader.readline(remaining)
        if line is None:
            return None
        try:
            message = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(message, dict) and message.get("id") == want_id:
            return message


# --- the seven steps -------------------------------------------------------------


def step_help(exe: Path, env: dict) -> None:
    """1. ``--help``: exit 0, and serve/stdio/init are all advertised."""
    result = _run([exe, "--help"], env, _BOOT_TIMEOUT_S)
    missing = [word for word in ("serve", "stdio", "init") if word not in result.stdout]
    if result.returncode != 0 or missing:
        raise StepFailed(
            "1. --help",
            f"exit {result.returncode}, missing from output: {missing}",
            result.stdout,
            result.stderr,
        )
    print("ok 1. gwb --help")


def step_init(exe: Path, env: dict, ws: Path, cfg_dir: Path) -> None:
    """2. ``init``: exit 0, config.json written, MCP URL printed."""
    result = _run(
        [
            exe,
            "init",
            "--workspace",
            str(ws),
            "--connect",
            "local",
            "--language",
            "en",
            "--yes",
        ],
        env,
        _BOOT_TIMEOUT_S,
    )
    ok = (
        result.returncode == 0
        and (cfg_dir / "config.json").is_file()
        and "/mcp" in result.stdout
    )
    if not ok:
        raise StepFailed(
            "2. init",
            f"exit {result.returncode}, config.json exists="
            f"{(cfg_dir / 'config.json').is_file()}, '/mcp' in output="
            f"{'/mcp' in result.stdout}",
            result.stdout,
            result.stderr,
        )
    print("ok 2. init --workspace ... --connect local --language en --yes")


def step_doctor(exe: Path, env: dict) -> None:
    """3. ``doctor``: exit 0, report ends in an OK verdict."""
    result = _run([exe, "doctor"], env, _BOOT_TIMEOUT_S)
    if result.returncode != 0 or "OK" not in result.stdout:
        raise StepFailed(
            "3. doctor",
            f"exit {result.returncode}, 'OK' in output={'OK' in result.stdout}",
            result.stdout,
            result.stderr,
        )
    print("ok 3. doctor")


def step_stdio_and_codemode(exe: Path, env: dict) -> None:
    """4 + 5. One stdio session: handshake, tools/list, Code Mode, exit.

    Step 4 is the handshake (initialize → ``gemini-win-bridge``,
    tools/list → ``execute``); step 5 runs ``print(6*7)`` through the
    ``execute`` tool and demands ``[line 1] 42`` — which only works if
    the frozen build successfully re-executed itself as the Code Mode
    worker.  Closing stdin must end the process promptly.
    """
    proc = subprocess.Popen(
        [str(exe), "stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    reader = _LineReader(proc.stdout)
    stderr_tail: list = []
    threading.Thread(
        target=_drain, args=(proc.stderr, stderr_tail), daemon=True
    ).start()

    def diag() -> tuple:
        return "\n".join(stderr_tail)

    try:
        # --- step 4: the handshake ------------------------------------
        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "gwb-smoke", "version": "0"},
                },
            },
        )
        response = _recv(reader, 1, _BOOT_TIMEOUT_S)
        name = ""
        if response is not None:
            name = (
                response.get("result", {}).get("serverInfo", {}).get("name") or ""
            )
        if response is None or name != "gemini-win-bridge":
            raise StepFailed(
                "4. stdio initialize",
                f"serverInfo.name={name!r} (response={response!r})",
                out=diag(),
            )
        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        response = _recv(reader, 2, _RPC_TIMEOUT_S)
        if response is None or "execute" not in json.dumps(response):
            raise StepFailed(
                "4. stdio tools/list",
                f"'execute' not offered (response={response!r})",
                out=diag(),
            )
        print("ok 4. stdio handshake (initialize + tools/list)")

        # --- step 5: Code Mode through the frozen worker ---------------
        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {
                        "code": "print(6*7)",
                        "yield_time_ms": 10000,
                    },
                },
            },
        )
        expected = "[line 1] 42"
        text = ""
        call_id, next_id = 3, 4
        deadline = time.monotonic() + _CODEMODE_DEADLINE_S
        while expected not in text:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            response = _recv(reader, call_id, remaining)
            if response is None:
                break
            call_id, next_id = next_id, next_id + 1
            result = response.get("result")
            text = json.dumps(result) if result is not None else ""
            if expected in text:
                break
            try:
                snapshot = json.loads(result["content"][0]["text"])
            except (KeyError, IndexError, TypeError, ValueError):
                break  # not a snapshot at all — report it below
            if snapshot.get("status") != "running":
                break  # finished (or failed) without the expected line
            # Still running: the frozen worker is still booting — poll.
            _send(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": call_id,
                    "method": "tools/call",
                    "params": {
                        "name": "poll_execution",
                        "arguments": {
                            "execution_id": snapshot.get("execution_id"),
                            "yield_time_ms": 10000,
                        },
                    },
                },
            )
        if expected not in text:
            raise StepFailed(
                "5. code mode execute",
                f"no {expected!r} in the execution result",
                out=text + diag(),
            )
        # stdin EOF ends the session — the server must not linger.
        proc.stdin.close()
        try:
            proc.wait(_STDIO_EXIT_S)
        except subprocess.TimeoutExpired:
            raise StepFailed(
                "5. code mode execute",
                f"the stdio process did not exit within {_STDIO_EXIT_S:.0f} s "
                "after stdin EOF",
                out=diag(),
            ) from None
        print("ok 5. code mode execute -> [line 1] 42; stdio exits on EOF")
    finally:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                pass


def _read_pid(pid_path: Path):
    """The server.pid record, or None while it is missing/corrupt."""
    try:
        data = json.loads(pid_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def step_serve(exe: Path, env: dict, cfg_dir: Path) -> None:
    """6. ``serve``: pid file, /healthz, and a clean death under stop."""
    pid_path = cfg_dir / "server.pid"
    proc = subprocess.Popen(
        [str(exe), "serve"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    try:
        info = None
        deadline = time.monotonic() + _PID_TIMEOUT_S
        while time.monotonic() < deadline:
            info = _read_pid(pid_path)
            if isinstance(info, dict) and isinstance(info.get("port"), int):
                break
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise StepFailed(
                    "6. serve",
                    f"the server exited early rc={proc.returncode}",
                    out,
                    err,
                )
            time.sleep(0.2)
        if not isinstance(info, dict) or not isinstance(info.get("port"), int):
            raise StepFailed(
                "6. serve",
                f"server.pid never named a port within {_PID_TIMEOUT_S:.0f} s",
            )
        port = info["port"]

        body = None
        deadline = time.monotonic() + _HEALTH_TIMEOUT_S
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/healthz", timeout=2
                ) as res:
                    body = res.read().decode("utf-8", "replace")
                break
            except OSError:
                time.sleep(0.25)
        if body is None or "ok" not in body:
            raise StepFailed(
                "6. serve",
                f"/healthz on port {port} never answered ok (last body: {body!r})",
            )

        result = _run([exe, "stop"], env, _BOOT_TIMEOUT_S)
        if result.returncode != 0:
            raise StepFailed(
                "6. serve",
                f"'gwb stop' exited {result.returncode}",
                result.stdout,
                result.stderr,
            )
        try:
            proc.wait(_STOP_EXIT_S)
        except subprocess.TimeoutExpired:
            raise StepFailed(
                "6. serve",
                f"the server is still alive {_STOP_EXIT_S:.0f} s after 'stop'",
            ) from None
        print(f"ok 6. serve + /healthz (port {port}) + stop")
    finally:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                pass


def step_status(exe: Path, env: dict) -> None:
    """7. ``status`` after the stop: exit 1 and 'not running'."""
    result = _run([exe, "status"], env, _BOOT_TIMEOUT_S)
    if result.returncode != 1 or "not running" not in result.stdout:
        raise StepFailed(
            "7. status",
            f"exit {result.returncode}, 'not running' in output="
            f"{'not running' in result.stdout}",
            result.stdout,
            result.stderr,
        )
    print("ok 7. status -> not running")


def main(argv: list) -> int:
    """Run all seven steps against the exe named on the command line."""
    if len(argv) != 2:
        print(__doc__)
        return 2
    exe = Path(argv[1]).resolve()
    if not exe.is_file():
        print(f"FAIL: no such file: {exe}")
        return 1
    tmp = Path(tempfile.mkdtemp(prefix="gwb-smoke-"))
    try:
        cfg_dir = tmp / "config"
        ws = tmp / "ws"
        ws.mkdir(parents=True)
        # PYTHONIOENCODING pins the children's pipe output to UTF-8, so
        # every step can decode independently of the console code page.
        env = {
            **os.environ,
            "GWB_CONFIG_DIR": str(cfg_dir),
            "PYTHONIOENCODING": "utf-8",
        }
        step_help(exe, env)
        step_init(exe, env, ws, cfg_dir)
        step_doctor(exe, env)
        step_stdio_and_codemode(exe, env)
        step_serve(exe, env, cfg_dir)
        step_status(exe, env)
    except StepFailed as failed:
        print(f"FAIL {failed.step}: {failed.why}")
        if failed.out:
            print(f"--- stdout (last {_FAIL_OUTPUT_CHARS} chars) ---")
            print(_trunc(failed.out))
        if failed.err:
            print(f"--- stderr (last {_FAIL_OUTPUT_CHARS} chars) ---")
            print(_trunc(failed.err))
        return 1
    except subprocess.TimeoutExpired as timeout:
        print(f"FAIL: a step timed out: {timeout}")
        return 1
    finally:
        # ignore_errors: the one-file exe's temp dirs may still be
        # locked for a moment by a just-killed process.
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"smoke OK: {exe.name} passed all 7 steps")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
