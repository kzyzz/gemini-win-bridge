"""Windows Job Object helpers for command tasks (design §5.3, W-02).

A job object is the only reliable way to kill an MSYS (Git Bash)
process tree: MSYS spawns every exec'ed child through a short-lived
fork clone, so the grandchild's Windows ``ParentProcessId`` points at
a process that is already gone and tree walkers such as
``taskkill /T`` never reach it.  A process put in a job object before
it spawns takes the whole job with it: every descendant — native or
MSYS — joins the job, and ``TerminateJobObject`` kills them all.

The thin ctypes layer uses plain scalar arguments only (no structures),
so it carries no PyInstaller freezing risk.  Non-Windows platforms
never create jobs; every method degrades to a harmless ``False``.
"""

from __future__ import annotations

import sys

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32")
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
    ]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    #: Right needed to put a process into a job (and to terminate it).
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001


class Job:
    """One owned job-object handle.

    ``create()`` builds it; the handle is closed exactly once no matter
    how often :meth:`close` is called, so the runner and the terminator
    can both close safely.

    Must be assigned to the task's process *before* that process
    spawns children — descendants join the job only if their parent
    was already a member when they were created.
    """

    def __init__(self) -> None:
        self._handle = None
        if sys.platform == "win32":
            handle = _kernel32.CreateJobObjectW(None, None)
            if handle:
                self._handle = handle

    def assign(self, pid: int) -> bool:
        """Put the process *pid* into this job.

        False — without raising — when the platform is not Windows,
        the job was never created, or the process is already gone.
        """
        if self._handle is None:
            return False
        hproc = _kernel32.OpenProcess(
            _PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid
        )
        if not hproc:
            return False
        try:
            return bool(_kernel32.AssignProcessToJobObject(self._handle, hproc))
        finally:
            _kernel32.CloseHandle(hproc)

    def terminate(self) -> bool:
        """Terminate every process in this job.

        False when there is no handle to terminate through; the caller
        then falls back to the taskkill tree kill.
        """
        if self._handle is None:
            return False
        return bool(_kernel32.TerminateJobObject(self._handle, 1))

    def close(self) -> None:
        """Close the job handle; safe to call more than once."""
        handle, self._handle = self._handle, None
        if handle is not None:
            _kernel32.CloseHandle(handle)


def create() -> Job | None:
    """A fresh job object, or ``None`` off Windows.

    The caller keeps the returned :class:`Job` referenced (the owning
    ``Task`` holds it) so the job stays alive as long as the task runs.
    """
    if sys.platform != "win32":
        return None
    return Job()
