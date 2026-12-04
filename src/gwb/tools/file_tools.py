"""Handlers for ``read_file``, ``write_file``, ``edit_file`` and ``list_dir``.

The handlers follow one shape: read and validate the arguments, resolve
the path through the guard, run the underlying file operation and turn
its outcome into content blocks.  They never catch exceptions — the
dispatcher's normalization and auditing take care of that — and the
blocks they return are only ``text`` or ``image``.
"""

from __future__ import annotations

import json
import os
import subprocess

from gwb.context import AppContext
from gwb.files import edit, read, search, write
from gwb.i18n import t
from gwb.runtime.session import current_session_id
from gwb.tools.dispatcher import Handler, ToolError, opt_bool, opt_int, req, text

_READ_FILES_MAX = 20
_READ_FILES_MAX_BYTES = 90 * 1024
_SUMMARY_SKIP_DIRS = frozenset(
    {".git", ".venv", "venv", "__pycache__", "node_modules", "dist", "build", ".pytest_cache"}
)


def claim_or_raise(ctx: AppContext, real: str, sid: str) -> None:
    """Refuse *real* when another session has claimed it (design §5.7).

    Walks every live session; the first *other* session whose claims
    overlap *real* (equal, ancestor or descendant) wins and the write is
    rejected with the ``tool.claimed`` message naming that session.
    """
    for other in ctx.sessions.all():
        if other.id != sid and other.claims.conflict(real):
            raise ToolError(t("tool.claimed", ctx.lang, path=real, session=other.id))


async def _read_file(ctx: AppContext, args: dict) -> list[dict]:
    path = req(args, "Path")
    start = opt_int(args, "StartLine", None)
    end = opt_int(args, "EndLine", None)
    offset = opt_int(args, "ByteOffset", 0)
    real = ctx.guard.resolve_read(path)
    return read.read_file(real, start, end, offset)


async def _write_file(ctx: AppContext, args: dict) -> list[dict]:
    # ArtifactMetadata (object or null) is accepted for compatibility
    # with the published schema and deliberately ignored.
    path = req(args, "Path")
    content = req(args, "Content")
    overwrite = opt_bool(args, "Overwrite", False)
    append = opt_bool(args, "Append", False)
    real = ctx.guard.resolve_write(path)
    sid = current_session_id()
    claim_or_raise(ctx, real, sid)
    out = write.write_file(real, content, overwrite, append)
    ctx.session().claims.claim(real)
    return [text(out)]


async def _edit_file(ctx: AppContext, args: dict) -> list[dict]:
    # ArtifactMetadata (object or null) is accepted for compatibility
    # with the published schema and deliberately ignored.
    path = req(args, "Path")
    target = req(args, "Target")
    replacement = req(args, "Replacement")
    replace_all = opt_bool(args, "ReplaceAll", False)
    real = ctx.guard.resolve_write(path)
    sid = current_session_id()
    claim_or_raise(ctx, real, sid)
    out = edit.edit_file(real, target, replacement, replace_all)
    ctx.session().claims.claim(real)
    return [text(out)]


async def _list_dir(ctx: AppContext, args: dict) -> list[dict]:
    path = req(args, "Path")
    real = ctx.guard.resolve_read(path)
    if not os.path.isdir(real):
        raise ToolError("Path must be a directory")
    return [text(search.list_dir(ctx.guard, real))]


async def _read_files(ctx: AppContext, args: dict) -> list[dict]:
    paths = args.get("Paths")
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
        raise ToolError("Paths must be a non-empty list of absolute Windows paths")
    if len(paths) > _READ_FILES_MAX:
        raise ToolError(f"Paths supports at most {_READ_FILES_MAX} files per call")
    sections: list[str] = []
    total = 0
    for raw_path in paths:
        try:
            real = ctx.guard.resolve_read(raw_path)
            blocks = read.read_file(real, None, None, 0)
            body = "\n".join(
                b.get("text", "[image]") if b.get("type") == "text" else "[image]"
                for b in blocks
            )
            section = f"=== {real} ===\n{body}"
        except Exception as exc:
            section = f"=== {raw_path} ===\nERROR: {exc}"
        encoded = section.encode("utf-8", errors="replace")
        if total + len(encoded) > _READ_FILES_MAX_BYTES and sections:
            sections.append(f"... truncated after {len(sections)} files (90 KB cap)")
            break
        sections.append(section)
        total += len(encoded)
    return [text("\n\n".join(sections))]


async def _project_summary(ctx: AppContext, args: dict) -> list[dict]:
    path = req(args, "Path")
    max_depth = max(1, min(4, opt_int(args, "MaxDepth", 2) or 2))
    max_entries = max(10, min(500, opt_int(args, "MaxEntries", 200) or 200))
    real = ctx.guard.resolve_read(path)
    if not os.path.isdir(real):
        raise ToolError("Path must be a directory")

    entries: list[str] = []
    truncated = False

    def _walk(cur: str, rel_prefix: str, depth: int) -> None:
        nonlocal truncated
        if depth > max_depth or truncated:
            return
        try:
            items = sorted(os.scandir(cur), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        except OSError:
            return
        for item in items:
            if len(entries) >= max_entries:
                truncated = True
                return
            if item.is_dir(follow_symlinks=False) and item.name in _SUMMARY_SKIP_DIRS:
                continue
            try:
                ctx.guard.resolve_read(item.path)
            except Exception:
                continue
            rel = f"{rel_prefix}/{item.name}" if rel_prefix else item.name
            is_dir = item.is_dir(follow_symlinks=False)
            entries.append(f"{rel}/" if is_dir else rel)
            if is_dir and depth < max_depth:
                _walk(item.path, rel, depth + 1)

    _walk(real, "", 1)

    git_status = None
    if os.path.isdir(os.path.join(real, ".git")):
        try:
            proc = subprocess.run(
                ["git", "-C", real, "status", "-sb"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                git_status = (proc.stdout or "").strip()
        except (OSError, subprocess.SubprocessError):
            git_status = None

    summary = {
        "root": real,
        "max_depth": max_depth,
        "truncated": truncated,
        "entries": entries,
        "git_status": git_status,
    }
    return [text(json.dumps(summary, ensure_ascii=False, indent=2))]


def handlers() -> dict[str, Handler]:
    """The file tool handlers, keyed by tool name."""
    return {
        "read_file": _read_file,
        "write_file": _write_file,
        "edit_file": _edit_file,
        "list_dir": _list_dir,
        "read_files": _read_files,
        "project_summary": _project_summary,
    }
