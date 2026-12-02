"""Path classification helpers shared across gwb."""

from __future__ import annotations

import re

_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def is_absolute(p: str) -> bool:
    """True if *p* is a Windows-style absolute path.

    Accepts drive-letter paths (``C:\\x`` or ``C:/x``) and UNC-style paths
    starting with ``\\\\`` or ``//``.
    """
    if not isinstance(p, str):
        return False
    return bool(_DRIVE.match(p)) or p.startswith("\\") or p.startswith("//")
