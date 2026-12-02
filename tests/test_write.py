r"""Tests for gwb.files.write: atomic writes, append, read-only guard."""

from __future__ import annotations

import os
import stat as stat_m

import pytest

from gwb.files.paths import PathError, resolve_real
from gwb.files.write import atomic_write, is_readonly, write_file


def test_create_with_parent_dirs(tmp_path):
    p = tmp_path / "new" / "d" / "f.txt"
    result = write_file(str(p), "x", False, False)
    assert p.read_bytes() == b"x"
    assert isinstance(result, str) and str(p) in result


def test_utf8_content_written_bytewise(tmp_path):
    p = tmp_path / "u.txt"
    write_file(str(p), "中文\nsecond\n", False, False)
    assert p.read_bytes() == "中文\nsecond\n".encode("utf-8")


def test_existing_without_overwrite_refused(tmp_path):
    p = tmp_path / "f.txt"
    write_file(str(p), "first", False, False)
    with pytest.raises(PathError, match="file exists; set Overwrite=true"):
        write_file(str(p), "second", False, False)
    assert p.read_bytes() == b"first"


def test_overwrite_and_append_are_exclusive(tmp_path):
    p = tmp_path / "f.txt"
    write_file(str(p), "v", False, False)
    with pytest.raises(PathError, match="mutually exclusive"):
        write_file(str(p), "w", True, True)
    assert p.read_bytes() == b"v"  # nothing changed


def test_overwrite_replaces(tmp_path):
    p = tmp_path / "f.txt"
    write_file(str(p), "old", False, False)
    assert "wrote" in write_file(str(p), "new", True, False)
    assert p.read_bytes() == b"new"


def test_append_concatenates(tmp_path):
    p = tmp_path / "f.txt"
    write_file(str(p), "a\n", False, False)
    assert "appended" in write_file(str(p), "b", False, True)
    assert p.read_bytes() == b"a\nb"


def test_append_adds_missing_newline(tmp_path):
    p = tmp_path / "f.txt"
    p.write_bytes(b"no newline")
    write_file(str(p), "next", False, True)
    assert p.read_bytes() == b"no newline\nnext"


def test_append_creates_file_with_parents(tmp_path):
    p = tmp_path / "deep" / "dir" / "f.txt"
    write_file(str(p), "first line", False, True)
    assert p.read_bytes() == b"first line"  # no separating newline


def test_append_to_empty_file_gets_no_newline(tmp_path):
    p = tmp_path / "e.txt"
    p.write_bytes(b"")
    write_file(str(p), "x", False, True)
    assert p.read_bytes() == b"x"


def test_readonly_overwrite_refused_and_clean(tmp_path):
    p = tmp_path / "ro.txt"
    p.write_bytes(b"original")
    os.chmod(p, stat_m.S_IREAD)
    try:
        with pytest.raises(PathError, match="file is read-only; refusing"):
            write_file(str(p), "replacement", True, False)
        assert p.read_bytes() == b"original"
        assert [e for e in os.listdir(tmp_path) if e.startswith(".ro.txt.")] == []
    finally:
        os.chmod(p, stat_m.S_IWRITE)  # restore writability for tmp cleanup


def test_append_to_readonly_file_wrapped(tmp_path):
    p = tmp_path / "ro2.txt"
    p.write_bytes(b"data")
    os.chmod(p, stat_m.S_IREAD)
    try:
        with pytest.raises(PathError, match="cannot append"):
            write_file(str(p), "more", False, True)
        assert p.read_bytes() == b"data"
    finally:
        os.chmod(p, stat_m.S_IWRITE)


def test_symlink_target_replaced_atomically(tmp_path):
    target = tmp_path / "t.txt"
    target.write_bytes(b"old")
    link = tmp_path / "link"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("no permission to create symlinks on this runner")
    atomic_write(resolve_real(str(link)), b"new")
    assert target.read_bytes() == b"new"
    assert link.is_symlink()


def test_atomic_write_replaces_and_leaves_no_temp(tmp_path):
    p = tmp_path / "f.txt"
    p.write_bytes(b"old")
    atomic_write(str(p), b"new")
    assert p.read_bytes() == b"new"
    assert [e for e in os.listdir(tmp_path) if e.endswith(".tmp")] == []


def test_atomic_write_creates_missing_file(tmp_path):
    p = tmp_path / "f.txt"
    atomic_write(str(p), b"data")
    assert p.read_bytes() == b"data"


def test_atomic_write_missing_directory_wrapped(tmp_path):
    p = tmp_path / "nope" / "f.txt"
    with pytest.raises(PathError, match="cannot write"):
        atomic_write(str(p), b"data")
    assert not p.exists()


def test_atomic_write_readonly_target_wrapped_and_cleaned(tmp_path):
    # copymode propagates the read-only flag onto the temp file, the
    # replace onto a read-only target fails, and the temp file (now
    # read-only itself) must still be cleaned up.
    p = tmp_path / "ro.txt"
    p.write_bytes(b"keep")
    os.chmod(p, stat_m.S_IREAD)
    try:
        with pytest.raises(PathError):
            atomic_write(str(p), b"new")
        assert p.read_bytes() == b"keep"
        assert [e for e in os.listdir(tmp_path) if ".tmp" in e] == []
    finally:
        os.chmod(p, stat_m.S_IWRITE)


def test_parent_creation_failure_wrapped(tmp_path):
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    p = blocker / "sub" / "f.txt"
    with pytest.raises(PathError):
        write_file(str(p), "v", False, False)


def test_is_readonly_attribute(tmp_path):
    p = tmp_path / "f.txt"
    p.write_bytes(b"v")
    assert is_readonly(str(p)) is False
    os.chmod(p, stat_m.S_IREAD)
    assert is_readonly(str(p)) is True
    os.chmod(p, stat_m.S_IWRITE)
    assert is_readonly(str(p)) is False


def test_is_readonly_missing_file_is_writable(tmp_path):
    assert is_readonly(str(tmp_path / "missing.txt")) is False
