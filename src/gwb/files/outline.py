"""Lightweight symbol outline extraction for Python (AST) and JS/TS (line rules)."""

from __future__ import annotations

import ast
import os
import re

from gwb.constants import READ_MAX_BYTES
from gwb.files.access import PathGuard
from gwb.files.paths import PathError

OUTLINE_MAX_SYMBOLS_PER_FILE = 200
OUTLINE_MAX_BYTES = READ_MAX_BYTES

PY_EXTS = frozenset({".py"})
JS_EXTS = frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"})
SUPPORTED_EXTS = PY_EXTS | JS_EXTS

_JS_PATTERNS = (
    re.compile(
        r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)"
    ),
    re.compile(
        r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)"
    ),
    re.compile(
        r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?\([^)]*\)\s*=>"
    ),
    re.compile(
        r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?[A-Za-z_$][\w$]*\s*=>"
    ),
)


def _format_py_args(args: ast.arguments) -> str:
    names = [a.arg for a in args.posonlyargs] + [a.arg for a in args.args]
    if args.vararg:
        names.append(f"*{args.vararg.arg}")
    names.extend(a.arg for a in args.kwonlyargs)
    if args.kwarg:
        names.append(f"**{args.kwarg.arg}")
    return ", ".join(names)


def _py_outline(source: str) -> list[str]:
    tree = ast.parse(source)
    lines: list[str] = []

    def _visit(body: list[ast.stmt], depth: int) -> None:
        indent = "  " * depth
        for node in body:
            if len(lines) >= OUTLINE_MAX_SYMBOLS_PER_FILE:
                return
            if isinstance(node, ast.ClassDef):
                decs = (
                    " ".join(f"@{ast.unparse(d)}" for d in node.decorator_list) + " "
                    if node.decorator_list
                    else ""
                )
                lines.append(f"{indent}{node.lineno}: {decs}class {node.name}")
                _visit(node.body, depth + 1)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                decs = (
                    " ".join(f"@{ast.unparse(d)}" for d in node.decorator_list) + " "
                    if node.decorator_list
                    else ""
                )
                prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                sig = _format_py_args(node.args)
                lines.append(f"{indent}{node.lineno}: {decs}{prefix} {node.name}({sig})")
                _visit(node.body, depth + 1)

    _visit(tree.body, 0)
    if len(lines) >= OUTLINE_MAX_SYMBOLS_PER_FILE:
        lines.append(f"... [truncated: >{OUTLINE_MAX_SYMBOLS_PER_FILE} symbols]")
    return lines


def _js_outline(source: str) -> list[str]:
    lines: list[str] = []
    for lineno, raw in enumerate(source.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("//") or stripped.startswith("/*"):
            continue
        for pat in _JS_PATTERNS:
            if pat.match(raw):
                sig = stripped.rstrip("{").strip()
                lines.append(f"{lineno}: {sig}")
                break
        if len(lines) >= OUTLINE_MAX_SYMBOLS_PER_FILE:
            lines.append(f"... [truncated: >{OUTLINE_MAX_SYMBOLS_PER_FILE} symbols]")
            break
    return lines


def outline_file(path: str) -> list[str]:
    """Return symbol outline lines for a single Python or JS/TS file."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in SUPPORTED_EXTS:
        return []
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            source = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise PathError(f"cannot read {path}: {exc}") from exc
    if ext in PY_EXTS:
        try:
            return _py_outline(source)
        except SyntaxError as exc:
            return [f"[syntax error at line {exc.lineno}: {exc.msg}]"]
    return _js_outline(source)


def code_outline(
    guard: PathGuard,
    real_path: str,
    *,
    skip_dirs: frozenset[str],
) -> str:
    """Return a bounded symbol outline for a file or directory."""
    if os.path.isfile(real_path):
        ext = os.path.splitext(real_path)[1].lower()
        if ext not in SUPPORTED_EXTS:
            return f"=== {real_path} ===\n[unsupported extension for outline: {ext or 'none'}]"
        syms = outline_file(real_path)
        body = "\n".join(syms) if syms else "[no symbols found]"
        out = f"=== {real_path} ===\n{body}"
        if len(out.encode("utf-8")) > OUTLINE_MAX_BYTES:
            out = out.encode("utf-8")[:OUTLINE_MAX_BYTES].decode("utf-8", errors="ignore") + "\n... [truncated: 45 KB cap]"
        return out

    if not os.path.isdir(real_path):
        raise PathError("Path must be a file or directory")

    sections: list[str] = []
    total = 0
    truncated = False

    def _walk(cur: str) -> None:
        nonlocal total, truncated
        if truncated:
            return
        try:
            items = sorted(
                os.scandir(cur),
                key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
            )
        except OSError:
            return
        for item in items:
            if truncated:
                return
            if item.is_dir(follow_symlinks=False):
                if item.name in skip_dirs:
                    continue
                _walk(item.path)
                continue
            ext = os.path.splitext(item.name)[1].lower()
            if ext not in SUPPORTED_EXTS:
                continue
            try:
                real_item = guard.resolve_read(item.path)
                syms = outline_file(real_item)
            except Exception:
                continue
            if not syms:
                continue
            sec = f"=== {real_item} ===\n" + "\n".join(syms)
            enc = sec.encode("utf-8", errors="replace")
            if total + len(enc) > OUTLINE_MAX_BYTES and sections:
                sections.append("... [truncated: 45 KB output cap]")
                truncated = True
                return
            sections.append(sec)
            total += len(enc)

    _walk(real_path)
    return "\n\n".join(sections) if sections else "[no supported source symbols found]"
