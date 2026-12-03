#!/usr/bin/env python3
"""Build dist/gwb.exe with PyInstaller and smoke-test it (Task 29).

Usage::

    uv run python scripts/build_exe.py

Steps: print the previous build's size, run PyInstaller on
``packaging/gwb.spec`` (``--clean --noconfirm``), print the new exe's
size (warning past 80 MB — the textual + mcp baseline is 40-60 MB),
verify the embedded manifest still says ``longPathAware``, then hand
``dist/gwb.exe`` to ``scripts/smoke_exe.py``.  The exit code is
PyInstaller's or the smoke test's — 0 only when both succeed.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "dist" / "gwb.exe"
#: The build above this size is worth a second look (MB).
_SIZE_WARN_MB = 80


def _mb(nbytes: int) -> float:
    return nbytes / (1024 * 1024)


def main() -> int:
    if EXE.is_file():
        print(f"gwb.exe size before build: {_mb(EXE.stat().st_size):.1f} MB")
    else:
        print("no gwb.exe from a previous build")
    build = subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--clean",
            "--noconfirm",
            "packaging/gwb.spec",
        ],
        cwd=ROOT,
    )
    if build.returncode != 0:
        print(f"PyInstaller failed with exit code {build.returncode}", file=sys.stderr)
        return build.returncode
    if not EXE.is_file():
        print(f"PyInstaller reported success but {EXE} is missing", file=sys.stderr)
        return 1
    size = EXE.stat().st_size
    print(f"gwb.exe size after build: {size} bytes ({_mb(size):.1f} MB)")
    if _mb(size) > _SIZE_WARN_MB:
        print(
            f"warning: gwb.exe is larger than {_SIZE_WARN_MB} MB — "
            "check for accidentally collected packages"
        )
    # W-08, manifest verification without mt.exe/sigcheck: the manifest
    # rides in the one-file stub's resource section, so a plain byte
    # scan of the exe finds it.
    if b"longPathAware" not in EXE.read_bytes():
        print(
            "manifest check FAILED: 'longPathAware' not found in gwb.exe",
            file=sys.stderr,
        )
        return 1
    print("manifest check ok: longPathAware present in gwb.exe")
    smoke = subprocess.run([sys.executable, str(ROOT / "scripts" / "smoke_exe.py"), str(EXE)])
    return smoke.returncode


if __name__ == "__main__":
    sys.exit(main())
