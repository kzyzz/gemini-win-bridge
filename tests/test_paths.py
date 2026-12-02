r"""Tests for gwb.files.paths.

Absolute detection, long-path (``\\?\``) forms, canonical resolution of
8.3 short names and subst drives, and containment checks.
"""

from __future__ import annotations

import os
import sys

import pytest

from conftest import mount_subst, short_path_of, unmount_subst
from gwb.files.paths import (
    PathError,
    is_absolute,
    is_within,
    long_path,
    resolve_real,
    strip_long,
)


@pytest.mark.parametrize(
    "p",
    [
        r"E:\Trading\x",
        "E:/Trading/x",
        r"\\server\share\x",
        r"\\?\C:\x",
    ],
)
def test_is_absolute_accepts_windows_forms(p):
    assert is_absolute(p) is True


@pytest.mark.parametrize("p", ["x/y", "./a", r"..\a", "~", ""])
def test_is_absolute_rejects_relative_forms(p):
    assert is_absolute(p) is False


def test_long_path_prefix_threshold():
    short = "C:\\" + "a" * 100
    assert long_path(short) == short
    below = "C:\\" + "a" * 236  # 239 characters
    assert long_path(below) == below
    at_threshold = "C:\\" + "a" * 237  # exactly 240
    assert len(at_threshold) == 240
    assert long_path(at_threshold) == "\\\\?\\" + at_threshold
    over = "C:\\" + "a" * 300
    assert long_path(over) == "\\\\?\\" + over


def test_long_path_normalizes_slashes_when_prefixing():
    p = "C:/" + "a" * 300
    assert long_path(p) == "\\\\?\\" + p.replace("/", "\\")


def test_long_path_unc_is_always_extended():
    assert long_path(r"\\srv\share\x") == r"\\?\UNC\srv\share\x"
    assert long_path(r"\\srv\share\x").startswith("\\\\?\\UNC\\")
    assert long_path("//srv/share/x") == r"\\?\UNC\srv\share\x"


def test_long_path_leaves_prefixed_and_short_paths_alone():
    assert long_path(r"\\?\C:\x") == r"\\?\C:\x"
    assert long_path(r"\\?\UNC\srv\share\x") == r"\\?\UNC\srv\share\x"
    assert long_path("C:\\x") == "C:\\x"
    assert long_path("sub\\dir") == "sub\\dir"
    assert long_path("") == ""


def test_strip_long():
    assert strip_long(r"\\?\C:\x") == "C:\\x"
    assert strip_long(r"\\?\UNC\srv\share\x") == r"\\srv\share\x"
    assert strip_long(r"\\?\UNC\srv") == r"\\srv"
    assert strip_long("C:\\x") == "C:\\x"


def test_resolve_real_is_case_insensitive(tmp_path):
    upper = tmp_path / "A"
    upper.mkdir()
    (upper / "File.TXT").write_text("v", encoding="utf-8")
    assert resolve_real(str(upper)) == resolve_real(str(tmp_path / "a"))
    assert resolve_real(str(upper / "file.txt")) == resolve_real(
        str(upper / "File.TXT")
    )


def test_resolve_real_accepts_slashes_and_dotdot(tmp_path):
    d = tmp_path / "sub"
    d.mkdir()
    assert resolve_real(str(d).replace("\\", "/")) == resolve_real(str(d))
    assert resolve_real(str(d) + "\\..\\sub") == resolve_real(str(d))


def test_resolve_real_works_for_missing_paths(tmp_path):
    missing = tmp_path / "nope" / "deeper" / "f.txt"
    real = resolve_real(str(missing))
    assert real.endswith("nope\\deeper\\f.txt")


def test_resolve_real_is_idempotent(tmp_path):
    d = tmp_path / "Idem"
    d.mkdir()
    real = resolve_real(str(d / "x.txt"))
    assert resolve_real(real) == real


def test_deep_long_path_write_and_read(tmp_path):
    deep = tmp_path
    for i in range(30):
        deep = deep / ("level%02d_dir" % i)
    p = str(deep / "f.txt")
    assert len(p) > 260
    lp = long_path(p)
    assert lp.startswith("\\\\?\\")
    os.makedirs(os.path.dirname(lp), exist_ok=True)
    with open(lp, "w", encoding="utf-8") as fh:
        fh.write("payload")
    with open(lp, encoding="utf-8") as fh:
        assert fh.read() == "payload"
    assert strip_long(long_path(p)) == p
    assert resolve_real(p) == resolve_real(lp)


def test_is_within_containment():
    assert is_within("c:\\a\\b", "c:\\a") is True
    assert is_within("c:\\a", "c:\\a") is True
    assert is_within("c:\\ab", "c:\\a") is False
    assert is_within("c:\\", "c:\\a") is False


def test_is_within_ignores_case_and_slashes():
    assert is_within("C:\\A\\B", "c:\\a") is True
    assert is_within("C:/A/B", "c:\\a") is True
    assert is_within("c:\\a\\b", "c:\\a\\") is True


def test_is_within_unc():
    assert is_within(r"\\srv\share\x\y", r"\\srv\share\x") is True
    assert is_within(r"\\srv\share\x", r"\\srv\share\x") is True
    assert is_within(r"\\srv\other\x", r"\\srv\share\x") is False


def test_resolve_real_expands_83_short_names(tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windows only")
    long_dir = tmp_path / "long_directory_name"
    long_dir.mkdir()
    (long_dir / "k.txt").write_text("v", encoding="utf-8")
    short = short_path_of(str(long_dir))
    if os.path.normcase(short) == os.path.normcase(str(long_dir)):
        pytest.skip("8.3 short names are disabled on this volume")
    assert resolve_real(short) == resolve_real(str(long_dir))
    assert resolve_real(short + "\\k.txt") == resolve_real(
        str(long_dir / "k.txt")
    )


def test_resolve_real_resolves_subst_drives(tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windows only")
    f = tmp_path / "x.txt"
    f.write_text("x", encoding="utf-8")
    target = resolve_real(str(f))
    drive = mount_subst(str(tmp_path))
    if drive is None:
        pytest.skip("subst is unavailable on this runner")
    try:
        assert resolve_real(drive + "\\x.txt") == target
    finally:
        unmount_subst(drive)


def test_path_error_is_catchable_as_exception():
    with pytest.raises(PathError):
        raise PathError("boom")
