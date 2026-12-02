r"""Path normalization primitives for gwb.

Windows paths arrive in many shapes: drive letters, UNC shares, forward
or back slashes, 8.3 short names, symlinks and junctions, subst drives,
and the extended-length (``\\?\``) prefix.  The helpers here fold all of
those into one canonical form so callers can compare paths safely.
"""

from __future__ import annotations

import os
import re

from gwb.constants import LONG_PATH_MIN

_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")

# Prefix that lifts the 260-character path limit.
_LONG_PREFIX = "\\\\?\\"
# Extended-length form of UNC paths.
_LONG_UNC_PREFIX = "\\\\?\\UNC\\"


class PathError(Exception):
    """Raised when a path is invalid or outside permitted boundaries."""


def is_absolute(p: str) -> bool:
    """True if *p* is a Windows-style absolute path.

    Accepts drive-letter paths (``C:\\x`` or ``C:/x``) and UNC-style paths
    starting with ``\\\\`` or ``//``.
    """
    if not isinstance(p, str):
        return False
    return bool(_DRIVE.match(p)) or p.startswith("\\") or p.startswith("//")


def long_path(p: str) -> str:
    r"""Return *p* in extended-length form when required.

    - Paths already carrying the ``\\?\`` or ``\\?\UNC\`` prefix are
      returned unchanged.
    - UNC paths always become ``\\?\UNC\server\share``.
    - Drive paths of length >= ``LONG_PATH_MIN`` get the ``\\?\``
      prefix, with slashes normalized (the prefix disables parsing).
    - Everything else is returned as-is.
    """
    if p.startswith(_LONG_PREFIX):
        return p
    # The extended prefix turns off slash handling: backslashes only.
    q = p.replace("/", "\\")
    if q.startswith("\\\\"):
        return _LONG_UNC_PREFIX + q[2:]
    if len(q) >= LONG_PATH_MIN and _DRIVE.match(q):
        return _LONG_PREFIX + q
    return p


def strip_long(p: str) -> str:
    r"""Remove the extended-length prefix from *p*.

    ``\\?\UNC\server\share`` becomes ``\\server\share``; ``\\?\C:\x``
    becomes ``C:\x``; anything without the prefix is unchanged.
    """
    if p.startswith(_LONG_UNC_PREFIX):
        return "\\\\" + p[len(_LONG_UNC_PREFIX):]
    if p.startswith(_LONG_PREFIX):
        return p[len(_LONG_PREFIX):]
    return p


def resolve_real(p: str) -> str:
    r"""Canonical form of *p* for safe comparisons.

    Resolves symlinks, junctions, 8.3 short names and subst drives via
    ``realpath`` on the extended-length form of *p*, strips the prefix
    again, then normalizes separators and case.  The path does not need
    to exist: missing components are resolved lexically.
    """
    real = os.path.realpath(long_path(p))
    return os.path.normcase(os.path.normpath(strip_long(real)))


def is_within(child: str, parent: str) -> bool:
    r"""True if *child* is *parent* itself or lies somewhere below it.

    Comparison is case-insensitive (and slash-insensitive) on Windows.
    Inputs are expected in ``resolve_real`` form, but both sides are
    normcased defensively.
    """
    c = os.path.normcase(child)
    base = os.path.normcase(parent).rstrip("\\")
    if c == base:
        return True
    return c.startswith(base + "\\")
