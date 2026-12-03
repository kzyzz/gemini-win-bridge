# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the gwb one-file executable (Task 29, §3.9).

Every relative path in a spec file is anchored at the spec file's own
directory (SPECPATH = ``packaging/``), hence the ``../src`` prefixes:
the entry script is the package's ``__main__.py``, so ``gwb.exe`` and
``python -m gwb`` run exactly the same code — including the
``--code-mode-worker`` self re-exec the Code Mode manager uses on a
frozen build (gwb.codemode.manager checks ``sys.frozen``).

One file (no COLLECT), ``console=True`` because the stdio transport
needs a real stdout, ``upx=False`` to stay off antivirus heuristics,
and the ``longPathAware`` manifest (W-08) that sits next to this spec.
"""
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# textual's .tcss theme files and any packaged mcp data must ride along —
# both libraries load them relative to their package at runtime.
datas = collect_data_files("mcp") + collect_data_files("textual")


def _no_mcp_cli(name: str) -> bool:
    """Exclude the SDK's optional ``mcp.cli`` utility from collection.

    ``mcp.cli`` needs ``typer`` (the ``mcp[cli]`` extra, not a gwb
    dependency) and calls ``sys.exit`` on import when it is missing —
    a ``BaseException`` that even PyInstaller's ``on_error`` handling
    does not catch.  gwb uses only the SDK's server API and never
    imports ``mcp.cli``, so the recursion simply skips it.
    """
    return not (name == "mcp.cli" or name.startswith("mcp.cli."))


# dynamic imports PyInstaller cannot see statically: the SDK's optional
# protocol/server layers, textual's late-bound widgets and drivers, and
# the pywin32 modules the Windows helpers may import at runtime.
hiddenimports = (
    collect_submodules("mcp", filter=_no_mcp_cli)
    + collect_submodules("uvicorn")
    + collect_submodules("textual")
    + collect_submodules("starlette")
    + ["win32api", "win32con", "pywintypes", "pythoncom", "win32job"]
)

a = Analysis(
    ["../src/gwb/__main__.py"],
    pathex=["../src"],
    hiddenimports=hiddenimports,
    datas=datas,
    excludes=[],
)
pyz = PYZ(a.pure)

# One-file: everything into the exe, no COLLECT step.  `manifest` is
# anchored at SPECPATH too, i.e. packaging/gwb.exe.manifest.
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="gwb",
    console=True,
    upx=False,
    manifest="gwb.exe.manifest",
)
