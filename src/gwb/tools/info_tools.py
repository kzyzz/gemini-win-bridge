"""Handler for the ``server_info`` tool."""

from __future__ import annotations

import json

from gwb.context import AppContext
from gwb.tools.dispatcher import Handler, text


async def _server_info(ctx: AppContext, args: dict) -> list[dict]:
    info = {
        "connect": ctx.config.connect,
        "local_url": f"http://127.0.0.1:{ctx.config.listen_port}/mcp",
        "public_url": ctx.public_url,
        "workspace": list(ctx.config.workspace),
    }
    return [text(json.dumps(info, ensure_ascii=False))]


def handlers() -> dict[str, Handler]:
    """The info tool handlers, keyed by tool name."""
    return {"server_info": _server_info}
