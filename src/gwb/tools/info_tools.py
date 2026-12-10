"""Handler for the ``server_info`` tool."""

from __future__ import annotations

import json

from gwb.context import AppContext
from gwb.runtime.session import is_readonly_endpoint
from gwb.tools.dispatcher import Handler, text


def _overview() -> dict:
    import ctypes
    from ctypes import wintypes
    import os
    import shutil
    import sys
    import winreg
    from pathlib import Path

    class MemoryInfo(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
            (name, ctypes.c_ulonglong)
            for name in (
                "total_physical",
                "available_physical",
                "total_page",
                "available_page",
                "total_virtual",
                "available_virtual",
                "extended_virtual",
            )
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MemoryInfo)]
    kernel.GlobalMemoryStatusEx.restype = wintypes.BOOL
    kernel.GetTickCount64.restype = ctypes.c_ulonglong
    mem = MemoryInfo()
    mem.length = ctypes.sizeof(mem)
    version = sys.getwindowsversion()
    gib = lambda count: round(count / (1024**3), 2)
    data: dict = {
        "windows_build": version.build,
        "logical_processors": os.cpu_count(),
        "uptime_hours": round(kernel.GetTickCount64() / 3_600_000, 2),
        "fixed_volumes": [],
    }
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            data["processor"] = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    except OSError:
        pass
    if kernel.GlobalMemoryStatusEx(ctypes.byref(mem)):
        data["memory"] = {
            "total_gib": gib(mem.total_physical),
            "available_gib": gib(mem.available_physical),
            "load_percent": mem.load,
        }
    kernel.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    kernel.GetDriveTypeW.restype = wintypes.UINT
    for name in os.listdrives():
        if kernel.GetDriveTypeW(name) != 3:
            continue
        try:
            d = shutil.disk_usage(name)
        except OSError:
            continue
        data["fixed_volumes"].append(
            {"drive": Path(name).drive, "total_gib": gib(d.total), "free_gib": gib(d.free)}
        )
    return data


async def _server_info(ctx: AppContext, args: dict) -> list[dict]:
    port = ctx.port if ctx.port is not None else ctx.config.listen_port
    readonly = is_readonly_endpoint()
    suffix = "/mcp/readonly" if readonly else "/mcp"
    info: dict = {
        "connect": ctx.config.connect,
        "local_url": f"http://127.0.0.1:{port}{suffix}",
        "public_url": (
            f"{ctx.public_url.rstrip('/')}/readonly"
            if readonly and ctx.public_url
            else ctx.public_url
        ),
        "workspace": list(ctx.config.workspace),
    }
    if readonly:
        info["readonly"] = True
    else:
        import asyncio

        info["system_overview"] = await asyncio.to_thread(_overview)
    return [text(json.dumps(info, ensure_ascii=False))]


def handlers() -> dict[str, Handler]:
    """The info tool handlers, keyed by tool name."""
    return {"server_info": _server_info}
