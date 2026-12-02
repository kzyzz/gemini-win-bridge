"""Write-path claims (design §5.7).

A session claims every path it writes.  Before another session writes
path *p*, the caller checks ``conflict(p)`` and rejects the write when
any claimed path *q* makes *p* an ancestor or descendant of *q*
(including equality).  All comparisons run through ``resolve_real`` so
drive-letter case, slashes, 8.3 short names, subst drives, symlinks and
junctions fold into one canonical form.
"""

from __future__ import annotations

from gwb.files.paths import is_within, resolve_real


class Claims:
    """The set of paths one session has written, in canonical form."""

    def __init__(self) -> None:
        self.paths: set[str] = set()

    def claim(self, path: str) -> None:
        """Add *path* to the claimed set, stored via ``resolve_real``.

        Claiming again (same or differently-spelled path) is a no-op:
        the set holds canonical forms only.
        """
        self.paths.add(resolve_real(path))

    def conflict(self, path: str) -> bool:
        """True if *path* overlaps any claimed path.

        Overlap means *path* is an ancestor or descendant of some
        claimed path *q*, or equal to it.
        """
        p = resolve_real(path)
        return any(is_within(p, q) or is_within(q, p) for q in self.paths)
