r"""Shared fixtures and Windows interop helpers for the gwb tests."""

from __future__ import annotations

import ctypes
import string
import subprocess
import sys

import pytest

from gwb.files.access import PathGuard, sensitive_paths


def short_path_of(path: str) -> str:
    """8.3 short form of an existing *path* via GetShortPathNameW."""
    buf = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, 1024)
    if n == 0:
        raise OSError("GetShortPathNameW failed")
    return buf.value


def mount_subst(target: str) -> str | None:
    """Subst a free drive letter to *target*; return "X:" or None."""
    if sys.platform != "win32":
        return None
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    free = [
        letter
        for i, letter in enumerate(string.ascii_uppercase)
        if not (bitmask >> i) & 1
    ]
    for letter in reversed(free):
        drive = letter + ":"
        proc = subprocess.run(
            ["subst", drive, target], capture_output=True, text=True
        )
        if proc.returncode == 0:
            return drive
    return None


def unmount_subst(drive: str) -> None:
    """Remove a subst drive mapping created by :func:`mount_subst`."""
    subprocess.run(["subst", drive, "/d"], capture_output=True)


@pytest.fixture(autouse=True)
def _isolate_config_dir(tmp_path, monkeypatch):
    """Prevent tests from reading or writing the user's real config/history dir."""
    monkeypatch.setenv("GWB_CONFIG_DIR", str(tmp_path / "gwb_cfg"))


@pytest.fixture
def ws(tmp_path):
    """Workspace root: ``tmp_path/ws``, already created."""
    d = tmp_path / "ws"
    d.mkdir()
    return d


@pytest.fixture
def guard(ws, tmp_path):
    """PathGuard rooted at *ws*, with the test config dir blacklisted."""
    return PathGuard([str(ws)], sensitive_paths(tmp_path / "cfg"))
