"""MCP stdio transport (Task 24, W-05): the ``gwb stdio`` entrance.

stdout belongs exclusively to the SDK's JSON-RPC line protocol —
nothing here may print to it, diagnostics go to stderr — because a
client parses every stdout byte as a message.  The streams are
re-wrapped as UTF-8 first: the platform's stdio encoding on Windows is
a code page, which would corrupt every non-ASCII path in a message.
Dangerous commands are already unavailable in this mode
(``ctx.dangerous_ok`` is False, W-06); there is no approval page a
pipe could show.
"""

from __future__ import annotations

import asyncio
import sys

from mcp.server.stdio import stdio_server

from gwb.context import AppContext
from gwb.server.app import build_server


async def run_stdio_async(ctx: AppContext) -> None:
    """Serve one MCP session over this process's stdin/stdout.

    ``raise_exceptions=False`` so a client that breaks the protocol
    gets an error message, not a dead transport; the session ends when
    the read side sees EOF (the client closed its stdin).
    """
    server, _ = build_server(ctx)
    async with stdio_server() as (read, write):
        await server.run(
            read,
            write,
            server.create_initialization_options(),
            raise_exceptions=False,
        )


def run_stdio(ctx: AppContext) -> None:
    """Run :func:`run_stdio_async` to completion on a fresh event loop.

    ``reconfigure`` is guarded because stdout may be a pipe, a captured
    stream or (in a frozen build) something without the method at all;
    a stream that cannot be re-wrapped is left as-is rather than
    failing the whole transport.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            pass
    asyncio.run(run_stdio_async(ctx))
