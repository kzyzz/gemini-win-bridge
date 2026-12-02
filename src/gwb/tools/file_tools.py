"""Handlers for ``read_file``, ``write_file``, ``edit_file`` and ``list_dir``.

The handlers follow one shape: read and validate the arguments, resolve
the path through the guard, run the underlying file operation and turn
its outcome into content blocks.  They never catch exceptions — the
dispatcher's normalization and auditing take care of that — and the
blocks they return are only ``text`` or ``image``.
"""

from __future__ import annotations

import os

from gwb.context import AppContext
from gwb.files import edit, read, search, write
from gwb.i18n import t
from gwb.runtime.session import current_session_id
from gwb.tools.dispatcher import Handler, ToolError, opt_bool, opt_int, req, text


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


def handlers() -> dict[str, Handler]:
    """The file tool handlers, keyed by tool name."""
    return {
        "read_file": _read_file,
        "write_file": _write_file,
        "edit_file": _edit_file,
        "list_dir": _list_dir,
    }
