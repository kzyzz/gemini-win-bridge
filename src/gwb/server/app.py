"""MCP application assembly: tool table, instructions and server wiring.

Everything transport-independent lives here: the Gemini-compatible tool
definitions (``TOOLS``), the localized instruction templates
(``INSTRUCTIONS``) and the adapters that connect the SDK's low-level
:class:`~mcp.server.lowlevel.server.Server` to the dispatcher.  The HTTP
and stdio transports (Task 24) both start from :func:`build_server`, so
the two entrances behave identically.

The low-level ``Server`` is used deliberately (SDK 2.3 signature:
``Server(name, *, version=..., instructions=..., on_list_tools=...,
on_call_tool=...)``, result fields ``is_error``/``input_schema`` in
snake_case).  The high-level ``MCPServer``/``add_tool`` would wrap flat
arguments in ``{"args": {...}}``, which does not match the flat Gemini
parameter model, so it is not used.
"""

from __future__ import annotations

import importlib.metadata
from typing import Any

from mcp.server.lowlevel.server import Server
from mcp.types import (
    CallToolResult,
    ImageContent,
    ListToolsResult,
    TextContent,
    Tool,
    ToolAnnotations,
)

from gwb import __version__
from gwb.codemode.manager import ExecutionManager
from gwb.constants import (
    APP_NAME,
    FIND_MAX_HITS,
    GREP_MAX_HITS,
    INSTRUCTIONS_VERSION,
    LIST_DIR_MAX,
    PACKAGE,
    WAIT_MS_MAX,
    WAIT_MS_MIN,
)
from gwb.context import AppContext
from gwb.server.schema import sanitize
from gwb.tools import codemode_tools
from gwb.tools.dispatcher import Dispatcher, HANDLERS

SERVER_NAME = APP_NAME

#: Fallback when no installed distribution metadata can be found
#: (a frozen build, for instance).
_FALLBACK_VERSION = __version__


def version() -> str:
    """The server version from the installed distribution metadata.

    Both spellings are tried — the import name ``gwb`` and the
    distribution name ``gemini-win-bridge`` (what hatchling registers);
    a build without metadata falls back to the packaged constant.
    """
    for dist in (PACKAGE, APP_NAME):
        try:
            return importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            continue
    return _FALLBACK_VERSION


# Tool parameter names, required flags and casing follow the published
# Gemini-compatible contract exactly (task brief §2.2): ``toolSummary``,
# ``code``, ``yield_time_ms`` and ``execution_id`` are lower-case, every
# other parameter is PascalCase.
TOOLS: list[dict[str, Any]] = [
    {
        "name": "read_file",
        "description": (
            "Read a file. Lines come back numbered ('<line>\\t<text>'); when a "
            "limit cuts the output short, the tail explains how to continue "
            "with StartLine/EndLine/ByteOffset. Small images are inlined as "
            "image content."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Path": {
                    "type": "string",
                    "description": "Absolute Windows path of the file.",
                },
                "StartLine": {
                    "type": "integer",
                    "description": "First line to read (1-based).",
                },
                "EndLine": {
                    "type": "integer",
                    "description": "Last line to read (inclusive).",
                },
                "ByteOffset": {
                    "type": "integer",
                    "description": "Bytes to skip before reading (binary continuation).",
                },
            },
            "required": ["Path"],
        },
    },
    {
        "name": "write_file",
        "description": (
            "Write a file. Overwrite and Append are mutually exclusive; an "
            "existing file is only replaced with Overwrite=true. "
            "ArtifactMetadata is accepted for compatibility and ignored."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Path": {
                    "type": "string",
                    "description": "Absolute Windows path of the file.",
                },
                "Content": {
                    "type": "string",
                    "description": "Full text to write.",
                },
                "Overwrite": {
                    "type": "boolean",
                    "description": "Replace the file when it already exists.",
                },
                "Append": {
                    "type": "boolean",
                    "description": "Add to the end instead of replacing.",
                },
                "Confirm": {
                    "type": "boolean",
                    "description": "Retry after owner approval in review permission mode.",
                },
                "ArtifactMetadata": {"anyOf": [{"type": "object"}, {"type": "null"}]},
            },
            "required": ["Path", "Content"],
        },
    },
    {
        "name": "edit_file",
        "description": (
            "Edit a file by replacing an exact occurrence of Target with "
            "Replacement. When Target matches more than once, give more "
            "context or set ReplaceAll=true. ArtifactMetadata is accepted "
            "for compatibility and ignored."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Path": {
                    "type": "string",
                    "description": "Absolute Windows path of the file.",
                },
                "Target": {
                    "type": "string",
                    "description": "Exact text to find.",
                },
                "Replacement": {
                    "type": "string",
                    "description": "Text to put in place of Target.",
                },
                "ReplaceAll": {
                    "type": "boolean",
                    "description": "Replace every occurrence instead of exactly one.",
                },
                "Confirm": {
                    "type": "boolean",
                    "description": "Retry after owner approval in review permission mode.",
                },
                "ArtifactMetadata": {"anyOf": [{"type": "object"}, {"type": "null"}]},
            },
            "required": ["Path", "Target", "Replacement"],
        },
    },
    {
        "name": "list_dir",
        "description": (
            "List one directory. Entry names carry a trailing '/' for "
            f"directories; at most {LIST_DIR_MAX} entries are returned."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Path": {
                    "type": "string",
                    "description": "Absolute Windows path of the directory.",
                },
            },
            "required": ["Path"],
        },
    },
    {
        "name": "grep_search",
        "description": (
            "Search file contents under a path. Hits come back as "
            f"'file:line:text', at most {GREP_MAX_HITS} of them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Path": {
                    "type": "string",
                    "description": "Absolute Windows path where the search starts.",
                },
                "Query": {
                    "type": "string",
                    "description": "Text to find (or pattern with IsRegex).",
                },
                "CaseInsensitive": {
                    "type": "boolean",
                    "description": "Ignore letter case.",
                },
                "IsRegex": {
                    "type": "boolean",
                    "description": "Treat Query as a regular expression.",
                },
            },
            "required": ["Path", "Query"],
        },
    },
    {
        "name": "find_by_name",
        "description": (
            "Find files and directories by glob pattern under a path, "
            f"at most {FIND_MAX_HITS} hits."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Path": {
                    "type": "string",
                    "description": "Absolute Windows path where the search starts.",
                },
                "Pattern": {
                    "type": "string",
                    "description": "Glob pattern such as '*.py'.",
                },
            },
            "required": ["Path", "Pattern"],
        },
    },
    {
        "name": "run_command",
        "description": (
            "Run a shell command in the configured shell. toolSummary is one "
            "short sentence saying what the command is for and is required. "
            "A non-daemon command is awaited up to WaitMsBeforeAsync "
            f"milliseconds ({WAIT_MS_MIN}-{WAIT_MS_MAX}); when it is still "
            "running after that, follow up with manage_task. Dangerous "
            "commands are rejected until the owner approves them and the "
            "exact same call is retried with Confirm=true."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "CommandLine": {
                    "type": "string",
                    "description": "Command line to run.",
                },
                "toolSummary": {
                    "type": "string",
                    "description": "One short sentence saying what this command is for.",
                },
                "WaitMsBeforeAsync": {
                    "type": "integer",
                    "description": (
                        "Milliseconds to wait before the task becomes asynchronous."
                    ),
                },
                "IsDaemon": {
                    "type": "boolean",
                    "description": "Run as a daemon that is never waited for.",
                },
                "Confirm": {
                    "type": "boolean",
                    "description": (
                        "True when retrying a dangerous command after approval."
                    ),
                },
            },
            "required": ["CommandLine", "toolSummary"],
        },
    },
    {
        "name": "manage_task",
        "description": (
            "Follow up on tasks started by run_command: list them, check "
            "status, send input or kill."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Action": {
                    "type": "string",
                    "enum": ["list", "status", "send_input", "kill"],
                    "description": "What to do with the task.",
                },
                "TaskId": {
                    "type": "string",
                    "description": "The task to act on (required except for list).",
                },
                "Input": {
                    "type": "string",
                    "description": "Text to send to the task's input.",
                },
            },
            "required": ["Action"],
        },
    },
    {
        "name": "execute",
        "description": (
            "Run an async Python snippet (Code Mode). Prefer this over multiple "
            "sequential read/search calls when exploring a project or reading "
            "several files: call 'await tools.<name>({...})' in a loop and "
            "return a summary with a 'return' statement."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Python snippet to run.",
                },
                "yield_time_ms": {
                    "type": "integer",
                    "description": (
                        "Milliseconds to wait before the execution becomes asynchronous."
                    ),
                },
            },
            "required": ["code"],
        },
    },
    {
        "name": "poll_execution",
        "description": (
            "Wait for a running execution; yield_time_ms caps how long this "
            "call waits before the current state is returned."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "execution_id": {
                    "type": "string",
                    "description": "Execution to wait for.",
                },
                "yield_time_ms": {
                    "type": "integer",
                    "description": "Milliseconds to wait before returning the state.",
                },
            },
            "required": ["execution_id"],
        },
    },
    {
        "name": "cancel_execution",
        "description": "Cancel a running execution.",
        "input_schema": {
            "type": "object",
            "properties": {
                "execution_id": {
                    "type": "string",
                    "description": "Execution to cancel.",
                },
            },
            "required": ["execution_id"],
        },
    },
    {
        "name": "server_info",
        "description": (
            "Report the connection details: connect mode, local and public "
            "MCP addresses, and the workspace roots."
        ),
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "read_files",
        "description": (
            "Read up to 20 files in one call (respecting the workspace "
            "whitelist and sensitive-path blacklist, capped at 90 KB total). "
            "Small images are inlined as image content (labeled by filename "
            "when multiple images are returned)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of absolute Windows file paths to read.",
                },
            },
            "required": ["Paths"],
        },
    },
    {
        "name": "project_summary",
        "description": (
            "Return a compact directory tree (up to MaxDepth), git status, and "
            "workspace memory summary (when IncludeMemory=true) in a single call. "
            "If the user says 'continue' and progress is unclear, call memory_read "
            "first and then project_summary before editing files."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Path": {
                    "type": "string",
                    "description": "Absolute Windows path of the project root directory.",
                },
                "MaxDepth": {
                    "type": "integer",
                    "description": "Directory traversal depth (1-4, default 2).",
                },
                "MaxEntries": {
                    "type": "integer",
                    "description": "Maximum entries to return (10-500, default 200).",
                },
                "IncludeOutline": {
                    "type": "boolean",
                    "description": "Include symbol outline for top-level source files (default false).",
                },
                "IncludeMemory": {
                    "type": "boolean",
                    "description": "Include workspace memory last_updated and next_step summary (default true).",
                },
            },
            "required": ["Path"],
        },
    },
    {
        "name": "code_outline",
        "description": (
            "Return class, function, and method signatures with line numbers "
            "for a file or directory (200 symbols/file, 45 KB cap). Uses Python "
            "AST for .py and conservative line rules for JS/TS (JS/TS results "
            "are approximate)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Path": {
                    "type": "string",
                    "description": "Absolute Windows path to a source file or directory.",
                },
            },
            "required": ["Path"],
        },
    },
    {
        "name": "apply_patch",
        "description": (
            "Atomically apply contextual patches across one or more files. "
            "Matches exact text first, then ignores trailing whitespace; "
            "aborts the entire batch if any anchor is missing or ambiguous."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Patches": {
                    "type": "array",
                    "description": "List of patch hunks to apply atomically.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "Path": {
                                "type": "string",
                                "description": "Absolute Windows path of the file.",
                            },
                            "Target": {
                                "type": "string",
                                "description": "Exact lines to replace.",
                            },
                            "Replacement": {
                                "type": "string",
                                "description": "Replacement lines.",
                            },
                            "ContextBefore": {
                                "type": "string",
                                "description": "Optional anchor lines immediately before Target (up to 3 lines).",
                            },
                            "ContextAfter": {
                                "type": "string",
                                "description": "Optional anchor lines immediately after Target (up to 3 lines).",
                            },
                        },
                        "required": ["Path", "Target", "Replacement"],
                    },
                },
                "Confirm": {
                    "type": "boolean",
                    "description": "Retry with true after owner approval in review mode.",
                },
            },
            "required": ["Patches"],
        },
    },
    {
        "name": "memory_read",
        "description": (
            "Read the persistent progress memory (目标, 已定决策, 已改文件, 下一步, 未决问题) "
            "for a workspace. Always call memory_read first before starting work in a workspace "
            "or when continuing an earlier task; if non-empty, rely on its goals, decisions, "
            "and next step without re-asking the user."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Workspace": {
                    "type": "string",
                    "description": "Optional workspace root path (defaults to current/active workspace).",
                },
            },
            "required": [],
        },
    },
    {
        "name": "memory_update",
        "description": (
            "Atomically replace one fixed section ('目标', '已定决策', '已改文件', '下一步', '未决问题') "
            "of the workspace's persistent progress memory (32 KB max, no credentials/secrets). "
            "Call memory_update after meaningful decisions, file edits, or conclusions, and before "
            "ending a turn ensure '下一步' states the concrete next action. If memory conflicts with "
            "actual files, trust the files and fix memory with memory_update."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "Workspace": {
                    "type": "string",
                    "description": "Optional workspace root path (defaults to current/active workspace).",
                },
                "Section": {
                    "type": "string",
                    "description": "Fixed section title: 目标, 已定决策, 已改文件, 下一步, or 未决问题.",
                },
                "Content": {
                    "type": "string",
                    "description": "New Markdown body replacing that section.",
                },
                "ChangedFiles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of file change notes to append to 已改文件.",
                },
            },
            "required": ["Section", "Content"],
        },
    },
]

# Instructions shown to the model at initialize time.  ``{workspace}`` is
# the only placeholder; build_server renders it with the configured
# workspace roots (one per line) so the model sees the real paths.
INSTRUCTIONS: dict[str, str] = {
    "en": (
        f"{INSTRUCTIONS_VERSION}\n"
        "gemini-win-bridge: a Windows-native MCP tool server.\n"
        "\n"
        "Workspace roots (every path you read or write stays inside them):\n"
        "{workspace}\n"
        "\n"
        "Cross-Turn Continuation Protocol (applies to every workspace):\n"
        "1. Before your first tool call in a workspace, call memory_read to read that "
        "workspace's memory; if non-empty, continue from its 目标 (goals), 已定决策 (decisions), "
        "and 下一步 (next step) without re-asking the user about already-decided items.\n"
        "2. After every meaningful step (decision made, file modified, conclusion reached), "
        "call memory_update to update the corresponding section; before ending your turn, "
        "ensure the '下一步' section clearly states what to do next.\n"
        "3. When the user says 'continue' ('继续') and you are unsure of progress, call "
        "memory_read first and then project_summary; read both before taking action.\n"
        "4. When memory conflicts with current file contents, treat the files as ground truth "
        "and correct the memory with memory_update rather than editing files from stale memory.\n"
        "\n"
        "How to work:\n"
        "- Prefer execute (Code Mode) whenever exploring a codebase or reading/"
        "editing multiple files: batch list_dir, find_by_name, grep_search and "
        "read_file inside one snippet to save round-trips.\n"
        "- For a single targeted lookup, use list_dir, grep_search, find_by_name "
        "or read_file directly; read a file before editing it.\n"
        "- During multi-turn design, review, or planning discussions, stay "
        "grounded in the codebase by calling read-only tools (read_files, "
        "grep_search) to verify relevant files before advancing options.\n"
        "- Run tests, builds and git through run_command; its toolSummary "
        "argument is one short sentence saying what the command is for.\n"
        "\n"
        "Waiting rules for non-daemon commands:\n"
        f"- run_command waits WaitMsBeforeAsync milliseconds "
        f"({WAIT_MS_MIN}-{WAIT_MS_MAX}); when the task is still running "
        "after the wait, follow up with manage_task (Action=status, "
        "send_input or kill) using its taskId.\n"
        "\n"
        "Claim rule:\n"
        "- In default workspace mode, write claims are scoped by workspace; "
        "writes from another workspace to an overlapping claimed path are rejected.\n"
        "\n"
        "Dangerous commands:\n"
        "- A rejected dangerous command needs the owner's approval on the "
        "approval page; after approval, retry the exact same call with "
        "Confirm=true.\n"
        "\n"
        "Paths must be absolute Windows paths; use execute for batched "
        "operations."
    ),
    "zh": (
        f"{INSTRUCTIONS_VERSION}\n"
        "gemini-win-bridge：Windows 原生 MCP 工具服务器。\n"
        "\n"
        "工作区根（你的所有读写都必须位于这些路径之内）：\n"
        "{workspace}\n"
        "\n"
        "跨轮续作协议(每个工作区都适用):\n"
        "1. 在一个工作区的第一轮调用工具前,先调 memory_read 读该工作区记忆;若记忆非空,"
        "以其中的目标、已定决策、下一步为准续作,不要重新向用户追问已定事项。\n"
        "2. 每完成一个有意义的步骤(作出决策、改动文件、得出结论),调 memory_update 更新"
        "对应分节;结束本轮回复前,确保“下一步”一节写明了接下来要做什么。\n"
        "3. 用户说“继续”而你不确定进度时,先 memory_read,再 project_summary,两者都读完才动手。\n"
        "4. 记忆与当前文件内容冲突时,以文件内容为准,并在 memory_update 中修正记忆,不要按过期记忆改文件。\n"
        "\n"
        "工作方式：\n"
        "- 探索项目或读取/修改多个文件时，优先用一次 execute（Code Mode）在脚本内"
        "批量调用 tools.list_dir、tools.find_by_name、tools.grep_search、"
        "tools.read_file 并汇总返回，避免多次往返触发单轮调用上限。\n"
        "- 仅需单次定位或读取单个文件时，再直接调用对应工具；编辑前先读文件。\n"
        "- 进行多轮设计、评审或方案探讨时，结合 read_files、grep_search 等只读工具"
        "核对实际文件后再给出或推进下一项建议。\n"
        "- 测试、构建与 git 一律通过 run_command 执行；toolSummary 参数用"
        "一句话说明该命令的用途。\n"
        "\n"
        "非守护命令的等待规则：\n"
        f"- run_command 等待 WaitMsBeforeAsync 毫秒（{WAIT_MS_MIN}-"
        f"{WAIT_MS_MAX}）；等待结束仍在运行时，用 manage_task（Action="
        "status、send_input 或 kill）按 taskId 跟进。\n"
        "\n"
        "认领规则：\n"
        "- 默认 workspace 模式下按工作区键控写认领，同一工作区可跨会话续写，跨工作区重叠写入会被拒绝。\n"
        "\n"
        "危险命令：\n"
        "- 被拒绝的危险命令需要 owner 在审批页批准；批准后以 "
        "Confirm=true 重试同一调用。\n"
        "\n"
        "路径必须是绝对 Windows 路径；批量操作用 execute。"
    ),
}


_READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

_TOOL_ANNOTATIONS: dict[str, ToolAnnotations] = {
    "read_file": _READ_ONLY,
    "list_dir": _READ_ONLY,
    "grep_search": _READ_ONLY,
    "find_by_name": _READ_ONLY,
    "server_info": _READ_ONLY,
    "poll_execution": _READ_ONLY,
    "read_files": _READ_ONLY,
    "project_summary": _READ_ONLY,
    "code_outline": _READ_ONLY,
    "memory_read": _READ_ONLY,
    "memory_update": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
    "apply_patch": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    ),
    "write_file": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=False,
    ),
    "edit_file": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    ),
    "run_command": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=True,
    ),
    "manage_task": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=False,
    ),
    "execute": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=True,
    ),
    "cancel_execution": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
}


READONLY_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "read_files",
        "list_dir",
        "project_summary",
        "code_outline",
        "grep_search",
        "find_by_name",
        "server_info",
        "memory_read",
    }
)


def tool_defs(allowed: frozenset[str] | None = None) -> list[Tool]:
    """The tools as SDK ``Tool`` objects, schemas sanitized for Gemini."""
    return [
        Tool(
            name=tool["name"],
            description=tool["description"],
            input_schema=sanitize(tool["input_schema"]),
            annotations=_TOOL_ANNOTATIONS.get(tool["name"]),
        )
        for tool in TOOLS
        if allowed is None or tool["name"] in allowed
    ]


async def list_tools(allowed: frozenset[str] | None = None) -> ListToolsResult:
    """The ``tools/list`` result."""
    return ListToolsResult(tools=tool_defs(allowed))


def instructions_for(ctx: AppContext) -> str:
    """The INSTRUCTIONS entry for *ctx*'s language, roots rendered in.

    Every configured workspace root is listed (one per line) so the
    model sees the actual paths rather than a placeholder.
    """
    roots = "\n".join(f"- {root}" for root in ctx.config.workspace)
    return INSTRUCTIONS[ctx.lang].format(workspace=roots)


def session_id_of(request: Any) -> str | None:
    """The ``mcp-session-id`` header of *request*, or None.

    *request* is the transport request the SDK attaches to the request
    context — a Starlette request over HTTP, ``None`` on stdio.  Header
    lookup is case-insensitive, matching the SDK's own spelling.
    """
    if request is None:
        return None
    return request.headers.get("mcp-session-id")


async def call_tool(
    dispatcher: Dispatcher, name: str, args: dict, session_id: str | None
) -> CallToolResult:
    """Dispatch a tool call and adapt the blocks to MCP content.

    Text blocks become ``TextContent``, image blocks ``ImageContent``;
    ``is_error`` carries the dispatcher's verdict (unknown tools and
    every handler failure included).  ``session_id`` binds the call to
    an HTTP session so tasks, claims and audit entries land together.
    """
    blocks, err = await dispatcher.call(name, args, session_id)
    content = []
    for block in blocks:
        if block.get("type") == "image":
            content.append(
                ImageContent(
                    type="image",
                    data=str(block.get("data", "")),
                    mimeType=str(block.get("mimeType", "")),
                )
            )
        else:
            content.append(TextContent(type="text", text=str(block.get("text", ""))))
    return CallToolResult(content=content, is_error=err)


def build_server(
    ctx: AppContext, *, readonly: bool = False
) -> tuple[Server, Dispatcher]:
    """Assemble the low-level MCP server and its dispatcher.

    When *readonly* is True, only :data:`READONLY_TOOLS` are registered
    and exposed (for ``/mcp/readonly``).
    """
    if readonly:
        handlers = {k: v for k, v in HANDLERS.items() if k in READONLY_TOOLS}
        dispatcher = Dispatcher(ctx, handlers, readonly=True)
    else:
        dispatcher = Dispatcher(ctx, {**HANDLERS, **codemode_tools.handlers()})
        ctx.executions = ExecutionManager(dispatcher)
    allowed = READONLY_TOOLS if readonly else None
    server = Server(
        SERVER_NAME,
        version=version(),
        instructions=instructions_for(ctx),
        on_list_tools=lambda rc, params: list_tools(allowed),
        on_call_tool=lambda rc, params: call_tool(
            dispatcher,
            params.name,
            dict(params.arguments or {}),
            session_id_of(rc.request),
        ),
    )

    async def _audit_middleware(req_ctx: Any, call_next: Any) -> Any:
        result = await call_next(req_ctx)
        if getattr(req_ctx, "method", None) == "initialize":
            params = getattr(req_ctx, "params", None)
            client_info = params.get("clientInfo") if isinstance(params, dict) else None
            sid = session_id_of(getattr(req_ctx, "request", None)) or "stateless"
            ctx.audit.add(
                sid,
                "initialize",
                {
                    "clientInfo": client_info,
                    "readonly": readonly,
                    "instructions_version": INSTRUCTIONS_VERSION,
                },
                True,
                "initialized",
                event="initialize",
            )
        return result

    server.middleware.append(_audit_middleware)
    return server, dispatcher
