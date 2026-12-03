"""Clean-room self-check: prove the shipped surface mentions no similar project.

The design's clean-room rule says the deliverable may only reference the MCP
specification, Gemini's official connector help pages and the official docs
of the dependencies it uses.  This script greps the repository for the names
of two projects in the same space (spelled here as assembled parts so that
this file itself cannot match) and exits non-zero with the offending files
when any is found.

Scanned: every file in the repository except

- ``.git/``, caches and build output (``__pycache__``, ``.venv``, ``build``,
  ``dist/``, ``.pytest_cache``) — not part of the source;
- ``.superpowers/`` — local development state, untracked;
- ``docs/superpowers/`` — internal planning documents, where this check's
  own needles are written down (that reference is the only permitted one).

Usage: ``python scripts/check_cleanroom.py`` (exit 0 = clean).
"""

from __future__ import annotations

import sys
from pathlib import Path

#: The needles, assembled from parts so the scanner never matches itself.
NEEDLES = tuple(
    part.encode() for part in ("luck" + "fu", "gemini" + "-" + "hands")
)

#: Directories never scanned, with the reason documented in the docstring.
#: "superpowers" covers docs/superpowers (planning documents), the leading
#: dot the local development state of the same name.
SKIP_DIRS = {
    ".git",
    ".pytest_cache",
    ".superpowers",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "superpowers",
    "venv",
}


def iter_files(root: Path):
    """Every scannable file under *root*, depth-first, stable order."""
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.is_symlink():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        yield path


def find_violations(root: Path) -> list[Path]:
    """The files under *root* containing a needle (case-insensitive)."""
    hits: list[Path] = []
    for path in iter_files(root):
        try:
            blob = path.read_bytes()
        except OSError:
            continue  # unreadable (locked, permission) — not a violation
        lowered = blob.lower()
        if any(needle in lowered for needle in NEEDLES):
            hits.append(path)
    return hits


def main(argv: list[str] | None = None) -> int:
    """Run the scan and report; 0 when clean, 1 otherwise."""
    repo = Path(__file__).resolve().parent.parent
    hits = find_violations(repo)
    if hits:
        print("clean-room check FAILED: similar-project names found in:")
        for path in hits:
            print(f"  {path.relative_to(repo)}")
        return 1
    print(f"clean-room check OK: {repo} mentions no similar project")
    return 0


if __name__ == "__main__":
    sys.exit(main())
