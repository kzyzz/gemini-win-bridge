"""Single-instance helpers for the gwb server.

Currently just the process-liveness probe shared by the CLI (is there
already a server running?) and the command tools (is a killed task's
process really gone?).
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 0x102

if sys.platform == "win32":
    _kernel32 = ctypes.WinDLL("kernel32")
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.WaitForSingleObject.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def is_pid_alive(pid: int) -> bool:
    """True when a process with *pid* exists and has not exited yet.

    Windows: open the process and check its wait status —
    ``WAIT_TIMEOUT`` means the wait did not complete, so the process
    is still running.  ``SYNCHRONIZE`` must be
    requested on top of the query right, or ``WaitForSingleObject``
    fails with ``ERROR_ACCESS_DENIED`` on current Windows builds.
    Other platforms: the classic ``os.kill(pid, 0)`` probe, where a
    permission error still proves that the pid exists.
    """
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except PermissionError:
            return True
        except OSError:
            return False
        return True
    handle = _kernel32.OpenProcess(
        _PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid
    )
    if not handle:
        return False
    try:
        return _kernel32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT
    finally:
        _kernel32.CloseHandle(handle)
