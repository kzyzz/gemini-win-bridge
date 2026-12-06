"""Handlers for ``grep_search`` and ``find_by_name``."""

from __future__ import annotations

import re

from gwb.context import AppContext
from gwb.files import search
from gwb.tools.dispatcher import Handler, ToolError, opt_bool, req, text
from gwb.tools.file_tools import check_confinement


async def _grep_search(ctx: AppContext, args: dict) -> list[dict]:
    path = req(args, "Path")
    query = req(args, "Query")
    case_insensitive = opt_bool(args, "CaseInsensitive", False)
    is_regex = opt_bool(args, "IsRegex", False)
    real = ctx.guard.resolve_read(path)
    check_confinement(ctx, real, write=False)
    if not query:
        raise ToolError("Query is required")
    if is_regex:
        # Validate before the walk so a bad pattern is reported as a
        # plain tool error instead of an internal one.
        try:
            re.compile(query)
        except re.error:
            raise ToolError("Query is not a valid regular expression") from None
    out = search.grep_search(ctx.guard, real, query, case_insensitive, is_regex)
    return [text(out or "[no matches]")]


async def _find_by_name(ctx: AppContext, args: dict) -> list[dict]:
    path = req(args, "Path")
    pattern = req(args, "Pattern")
    real = ctx.guard.resolve_read(path)
    check_confinement(ctx, real, write=False)
    if not pattern:
        raise ToolError("Pattern is required")
    out = search.find_by_name(ctx.guard, real, pattern)
    return [text(out or "[no matches]")]


def handlers() -> dict[str, Handler]:
    """The search tool handlers, keyed by tool name."""
    return {
        "grep_search": _grep_search,
        "find_by_name": _find_by_name,
    }
