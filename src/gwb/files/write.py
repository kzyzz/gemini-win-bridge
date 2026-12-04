r"""Atomic file writing and appending for gwb.

``write_file`` expects an already-resolved real path (the output of
``PathGuard.resolve_write``); this module performs no whitelist or
blacklist checks of its own.  Every full write goes through
``atomic_write`` — a temp file in the target's own directory plus
``os.replace`` — so a crash can never leave a half-written file behind.
"""

from __future__ import annotations

import os
import secrets
import shutil
import stat as stat_m

from gwb.files.paths import PathError

#: Append path flags.  The recipe's ``O_WRONLY`` is opened as
#: ``O_RDWR`` instead: the last byte must actually be *read* to decide
#: whether a separating newline is needed, and reading a write-only
#: descriptor fails with ``EBADF`` on Windows.  An empty file is
#: recognized by the failing ``lseek(-1, SEEK_END)`` either way.
_APPEND_FLAGS = os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)


def is_readonly(path: str) -> bool:
    """True when *path* carries a read-only flag.

    On Windows this is the ``FILE_ATTRIBUTE_READONLY`` attribute
    (``st_file_attributes & 0x1``); on other platforms the owner write
    bit is checked.  A path that cannot be stat'ed counts as writable
    so that the subsequent open surfaces the real error.
    """
    try:
        st = os.stat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", None)
    if attrs is not None:
        return bool(attrs & stat_m.FILE_ATTRIBUTE_READONLY)
    return not st.st_mode & stat_m.S_IWUSR


def atomic_write(path: str, data: bytes) -> None:
    """Atomically replace *path* with *data*.

    Writes a temp file ``.{name}.{8 hex}.tmp`` in the same directory,
    flushes and fsyncs it, copies the existing target's mode onto it
    (best-effort) and finally moves it into place with ``os.replace``.
    Any ``OSError`` is wrapped in :class:`~gwb.files.paths.PathError`;
    the temp file is always cleaned up again.
    """
    directory = os.path.dirname(path) or "."
    tmp = os.path.join(
        directory, f".{os.path.basename(path)}.{secrets.token_hex(4)}.tmp"
    )
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(path):
            try:
                shutil.copymode(path, tmp)
            except OSError:
                pass  # best-effort: mode preservation must not block the write
        os.replace(tmp, path)
    except OSError as e:
        raise PathError(_io_error("write", path, e)) from e
    finally:
        _cleanup(tmp)


def write_file(
    path: str,
    content: str,
    overwrite: bool,
    append: bool,
    before_write: object | None = None,
) -> str:
    """Write *content* to *path* and return a short description.

    - ``overwrite`` and ``append`` together is an error.
    - Missing parent directories are created first.
    - An existing file is only replaced with ``overwrite=True``, and
      only when it is not read-only (the original is kept otherwise).
    - ``append`` adds to the end, creating the file when missing and
      inserting a newline first when the existing bytes do not end
      with one.
    """
    if overwrite and append:
        raise PathError("Overwrite and Append are mutually exclusive")
    data = content.encode("utf-8")
    directory = os.path.dirname(path)
    try:
        if directory:
            os.makedirs(directory, exist_ok=True)
    except OSError as e:
        raise PathError(_io_error("create parent directory of", path, e)) from e
    exists = os.path.exists(path)
    if exists and not overwrite and not append:
        raise PathError("file exists; set Overwrite=true to replace it")
    if exists and overwrite and is_readonly(path):
        raise PathError("file is read-only; refusing to overwrite")
    if callable(before_write):
        before_write(path)
    if append:
        _append(path, data)
        return f"appended {len(data)} bytes to {path}"
    atomic_write(path, data)
    return f"wrote {len(data)} bytes to {path}"


def _append(path: str, data: bytes) -> None:
    """Append *data* to *path*, separating it with a newline when the
    existing content does not already end with one (W-05)."""
    try:
        fd = os.open(path, _APPEND_FLAGS)
    except OSError as e:
        raise PathError(_io_error("append to", path, e)) from e
    try:
        last = b""
        try:
            os.lseek(fd, -1, os.SEEK_END)
            last = os.read(fd, 1)
        except OSError:
            pass  # empty file: nothing to separate the content from
        if last and last != b"\n":
            os.write(fd, b"\n")
        os.write(fd, data)
    except OSError as e:
        raise PathError(_io_error("append to", path, e)) from e
    finally:
        os.close(fd)


def _cleanup(tmp: str) -> None:
    """Best-effort removal of a leftover temp file.

    ``shutil.copymode`` may have propagated a read-only flag onto the
    temp file, in which case the plain unlink fails on Windows; clear
    the flag and retry once before giving up.
    """
    try:
        os.unlink(tmp)
    except OSError:
        try:
            os.chmod(tmp, stat_m.S_IWRITE)
            os.unlink(tmp)
        except OSError:
            pass


def _io_error(verb: str, path: str, e: OSError) -> str:
    """Human-readable message wrapping an ``OSError``."""
    return f"cannot {verb} {path}: {e.strerror or e}"
