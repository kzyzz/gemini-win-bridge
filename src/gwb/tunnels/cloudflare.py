"""The Cloudflare quick tunnel (trycloudflare, design §5.11, W-10).

``cloudflared tunnel --url`` without a named tunnel is the zero-config
mode: Cloudflare hands out a fresh ``*.trycloudflare.com`` name for
every start, so the public address simply does not exist until the
child prints it into its log.  A background thread therefore drains
the child's output — keeping the pipe empty for its whole lifetime —
while the caller polls for the URL.  The child is a real process gwb
owns, so stopping is the Task 12 tree kill, and nothing of it may
outlive the serve that started it.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import threading
import time
from collections import deque

from gwb.commands.terminate import terminate_tree
from gwb.i18n import t
from gwb.tunnels.base import TunnelError, hostname_of, resolve_binary

#: Fix hint when the binary is missing; gwb never installs it itself.
CLOUDFLARED_HINT = "winget install Cloudflare.cloudflared"

#: The trycloudflare URL a starting cloudflared prints into its log.
URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)

#: Log lines kept for the failure message.
_LOG_LINES = 200
#: Trailing lines of the log that go into the failure message.
_TAIL_LINES = 10
#: Poll interval while waiting for the URL to appear.
_POLL_S = 0.2
#: Total budget for the URL to appear before giving up.
_START_TIMEOUT_S = 30.0
#: Bound for the sync stop (taskkill, hard kill and waits together).
_STOP_TIMEOUT_S = 12.0
#: Seconds stop() gives the reader thread to hit EOF after the kill.
_READER_JOIN_S = 2.0
#: Seconds the failure path may wait to reap the already-dead child.
_REAP_S = 5.0

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class _ReaderState:
    """What the reader thread has seen so far.

    The two events are the only synchronization the poller needs:
    ``found`` says the URL is known, ``finished`` says the output hit
    EOF — cloudflared exited (or its pipe broke) — before or after.
    """

    def __init__(self) -> None:
        self.url: str | None = None
        self.found = threading.Event()
        self.finished = threading.Event()


def _pump(
    proc: subprocess.Popen, lines: deque[str], state: _ReaderState
) -> None:
    """Drain cloudflared's merged output for its whole lifetime.

    Reading must not stop at the URL: the child keeps logging, and a
    pipe nobody drains would fill its buffer and stall the tunnel.
    Every line lands in *lines* (bounded, so a chatty child cannot eat
    memory); the first trycloudflare URL wins.
    """
    try:
        for line in proc.stdout:
            lines.append(line)
            match = URL_RE.search(line)
            if match is not None and state.url is None:
                state.url = match.group(0)
                state.found.set()
    finally:
        state.finished.set()


class _AwaitableProc:
    """A plain :class:`subprocess.Popen` dressed for ``terminate_tree``.

    Task 12's terminate_tree is written against asyncio subprocesses,
    where ``wait()`` is a coroutine; the cloudflared child is a sync
    Popen because a plain thread drains its output.  Everything else
    the terminator touches — ``returncode``, ``pid``, ``kill``,
    ``send_signal`` — is the same shape on both, so only ``wait()`` is
    bridged, and it blocks off the loop so the loop stays schedulable
    while the tree kill settles.
    """

    def __init__(self, proc: subprocess.Popen) -> None:
        self._proc = proc

    @property
    def pid(self) -> int:
        return self._proc.pid

    @property
    def returncode(self) -> int | None:
        return self._proc.returncode

    def send_signal(self, sig: int) -> None:
        self._proc.send_signal(sig)

    def kill(self) -> None:
        self._proc.kill()

    async def wait(self) -> int:
        return await asyncio.to_thread(self._proc.wait)


async def _stop_tree(proc: subprocess.Popen) -> None:
    """The Task 12 escalation over a sync Popen (see _AwaitableProc)."""
    await terminate_tree(_AwaitableProc(proc), can_signal=False)


def _terminate_sync(proc: subprocess.Popen) -> None:
    """Run :func:`_stop_tree` to completion from a sync context.

    ``stop()`` is sync by contract and may be called from inside
    serve's running event loop, where ``asyncio.run`` is forbidden —
    so the coroutine runs on a helper thread's own loop instead.
    """
    thread = threading.Thread(
        target=lambda: asyncio.run(_stop_tree(proc)),
        name="gwb-cloudflared-stop",
        daemon=True,
    )
    thread.start()
    thread.join(_STOP_TIMEOUT_S)


class CloudflareTunnel:
    """A running quick tunnel; the URL is the one cloudflared printed."""

    def __init__(
        self,
        proc: subprocess.Popen,
        url: str,
        *,
        reader: threading.Thread | None = None,
    ) -> None:
        self.proc = proc
        self.url = url
        self.hostname = hostname_of(url)
        self._reader = reader

    def stop(self) -> None:
        """Kill cloudflared and its whole tree (Task 12 escalation)."""
        _terminate_sync(self.proc)
        if self._reader is not None:
            # The pipe hit EOF the moment the tree died; give the
            # drainer a moment to wind down so nothing dangles.
            self._reader.join(_READER_JOIN_S)


async def start_cloudflare(port: int, *, lang: str = "en") -> CloudflareTunnel:
    """Start a quick tunnel for *port* and return its public URL.

    A child that dies before printing a URL surfaces its last log
    lines in the error; one that never says anything at all is killed
    after 30 s.  The URL itself is the only thing that comes back —
    the fresh random name is the address the owner must re-register
    in Gemini on every restart.
    """
    path = resolve_binary("cloudflared")
    if path is None:
        raise TunnelError(t("doctor.cloudflare_missing", lang), hint=CLOUDFLARED_HINT)
    try:
        proc = subprocess.Popen(
            [path, "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_NO_WINDOW,
        )
    except OSError as exc:
        raise TunnelError(
            t("serve.cloudflare_failed", lang, detail=str(exc)),
            hint=CLOUDFLARED_HINT,
        ) from exc
    lines: deque[str] = deque(maxlen=_LOG_LINES)
    state = _ReaderState()
    reader = threading.Thread(
        target=_pump, args=(proc, lines, state), name="gwb-cloudflared", daemon=True
    )
    reader.start()
    deadline = time.monotonic() + _START_TIMEOUT_S
    try:
        while True:
            if state.url is not None:
                return CloudflareTunnel(proc, state.url + "/mcp", reader=reader)
            if state.finished.is_set():
                # cloudflared died before printing its URL: reap it and
                # report the tail of what it had to say.
                try:
                    proc.wait(_REAP_S)
                except subprocess.TimeoutExpired:
                    pass
                tail = "".join(list(lines)[-_TAIL_LINES:])
                raise TunnelError(
                    t("serve.cloudflare_failed", lang, detail=tail),
                    hint=CLOUDFLARED_HINT,
                )
            if time.monotonic() > deadline:
                await _stop_tree(proc)
                raise TunnelError(t("serve.tunnel_timeout", lang))
            await asyncio.sleep(_POLL_S)
    except (asyncio.CancelledError, KeyboardInterrupt):
        # Ctrl+C before serve's own cleanup exists: a child gwb
        # spawned may not outlive the process that never served (§5.3).
        _terminate_sync(proc)
        raise
