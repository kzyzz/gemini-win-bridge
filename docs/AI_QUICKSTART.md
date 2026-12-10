# GeminiWinBridge (`gwb`) — AI-Readable Quickstart & Architecture Reference

> **Upstream & License Attribution**: This repository is a derivative work based on [shiyuanzheng/gemini-win-bridge](https://github.com/shiyuanzheng/gemini-win-bridge) by `syen`, redistributed under the [MIT License](../LICENSE). Key enhancements in this fork include inline Windows desktop confirmation dialogs (`MessageBoxW`), 2-hour HTTP session idle timeout (`SESSION_IDLE_S`), OAuth scope compatibility, credential-file path hardening, system overview diagnostics, and a modernized `/web` console UI.
>
> **Purpose**: Windows-native MCP (Model Context Protocol) server bridging **Gemini Web** (`gemini.google.com`) or local MCP clients to a Windows host's approved workspaces, shells, and Python Code Mode.

---

## 1. Repository Layout & Entry Points

| Path | Role |
|---|---|
| `src/gwb/cli.py` | CLI entry point (`gwb init`, `gwb serve`, `gwb doctor`, `gwb status`, `gwb stop`, `gwb config`) |
| `src/gwb/config.py` | Config schema, `GWB_CONFIG_DIR` resolution, `load_config()` / `save_config()` |
| `src/gwb/context.py` | `AppContext` & `make_context()` wiring config, guard, sessions, audit, approvals |
| `src/gwb/server/app.py` | MCP `Server` (`build_server`), `TOOLS` schema (18 tools), instructions |
| `src/gwb/server/http_app.py` | Starlette + `StreamableHTTPSessionManager` + OAuth 2.1 + `/healthz` + `/web` |
| `src/gwb/auth/provider.py` | Built-in OAuth 2.1 provider (PKCE, dynamic client registration, `clients.json`, DPAPI `tokens.dat`) |
| `src/gwb/tools/dispatcher.py` | `Dispatcher.call()` — session binding, confinement, audit logging, error mapping |
| `src/gwb/tools/command_tools.py` | `run_command` & `manage_task` (`git-bash` / `powershell` / `cmd`, `TaskRegistry`) |
| `src/gwb/tools/file_tools.py` | `read_file`, `read_files`, `write_file`, `edit_file`, `apply_patch`, `list_dir`, `project_summary`, `code_outline`, `memory_read`, `memory_update` |
| `src/gwb/tools/search_tools.py` | `grep_search`, `find_by_name` |
| `src/gwb/tools/codemode_tools.py` | `execute`, `poll_execution`, `cancel_execution` (sandboxed async Python calling `await tools.<name>({...})`) |
| `src/gwb/tools/info_tools.py` | `server_info` (URLs, workspaces, `system_overview` CPU/RAM/disk) |
| `src/gwb/security/guard.py` | AST-based command safety analyzer (`git-bash`, `powershell`, `cmd`) |
| `src/gwb/security/approvals.py` | Pending approval store (`Approvals`) with session/workspace matching & dedup |
| `src/gwb/web/pages.py` | Owner web console (`/web`) — CSP `default-src 'none'; style-src 'unsafe-inline'` |
| `src/gwb/web/oauth_pages.py` | OAuth consent page (`/web/authorize`) |
| `src/gwb/web/notify.py` | Native Windows `MessageBoxW` inline desktop approval (`request_desktop_approval`) + Windows Toast fallback |
| `src/gwb/tunnels/` | `tailscale.py` (`tailscale funnel`), `cloudflare.py` (`cloudflared`), `manager.py` |

---

## 2. Quick Setup & Run Commands

```powershell
# 1. Install (Python 3.12+ on Windows)
pip install -e .

# 2. Initialize workspace & connection mode
#    connect: local | tailscale | cloudflare | public
gwb init --workspace D:\code --connect tailscale

# 3. Verify environment (Python, git-bash, tunnel, DPAPI, ports)
gwb doctor

# 4. Start MCP + /web server
gwb serve

# 5. Check / stop
gwb status
gwb stop
```

### Environment Variables
- `GWB_CONFIG_DIR`: Override config/state directory (default: `%USERPROFILE%\.gemini-win-bridge`). Holds `config.json`, `auth.json`, `clients.json`, `tokens.dat`, `audit/`, `server.pid`. **Never commit this directory.**
- `GWB_NO_DESKTOP_PROMPT=1`: Disable native Windows `MessageBoxW` inline confirmation and fall back to `/web` + Toast approval.

---

## 3. Security, Permission Modes & Approval Flow

### `permissionMode` (`config.json`)
| Mode | Behavior |
|---|---|
| `default` *(recommended)* | Safe shell commands & workspace reads/writes run immediately. Dangerous commands (`rm -r`, `git reset --hard`, script files `.ps1`/`.bat`/`.sh`, disk/registry/persistence writes) require owner approval. |
| `auto` | Same as `default`, plus bounded deletes strictly inside configured workspace roots are auto-allowed. |
| `review` | Every command and file write requires owner approval. |
| `turbo` | Temporarily skips dangerous-command prompts for 30 minutes (audited, auto-reverts to `default`). |

### Approval Flow (Serve Mode)
1. **Inline Desktop Dialog (Primary on Windows)**: `request_desktop_approval()` displays a topmost `MessageBoxW` showing `workspace`, `operation`, and `reason`. Clicking **Yes** approves and executes immediately in the same MCP tool call (no `Confirm=true` retry needed); clicking **No** rejects immediately.
2. **Web Console Fallback (`/web`)**: When desktop prompting is unavailable (`GWB_NO_DESKTOP_PROMPT=1` or non-interactive session), `gwb` creates a pending approval, pops a Windows Toast, and returns `ToolError` with the approval ID; after owner approves on `/web`, the model retries the exact call with `Confirm=true`.

---

## 4. Available MCP Tools (18)

- **Files & Workspace**: `read_file`, `read_files`, `write_file`, `edit_file`, `apply_patch`, `list_dir`, `project_summary`, `code_outline`, `memory_read`, `memory_update`
- **Search**: `grep_search`, `find_by_name`
- **Shell & Tasks**: `run_command` (`CommandLine`, `toolSummary`, `WaitMsBeforeAsync`, `IsDaemon`, `Confirm`), `manage_task` (`list` | `status` | `send_input` | `kill`)
- **Code Mode**: `execute`, `poll_execution`, `cancel_execution`
- **Diagnostics**: `server_info`

---

## 5. Connecting Gemini Web (`gemini.google.com`)

1. Open `gemini.google.com/customize/connectors` → Add connector.
2. Paste the public `/mcp` URL printed by `gwb serve` (e.g., `https://<node>.ts.net/mcp` for Tailscale Funnel).
3. Leave **Client ID** and **Client Secret** blank (dynamic OAuth 2.1 registration + PKCE).
4. Enter the owner password on `/web/authorize`.
5. In Gemini Web chat, mention `@<connector-name>` to attach tools in the active turn.
   - Note: `server.http_app` sets `session_idle_timeout=7200` (2h) and `clients.json` backfills both `server:read` and `gemini-win-bridge` scopes.

---

## 6. Windows Auto-Start Pattern (Tailscale Mode)

If launching via Windows Task Scheduler (`AtLogOn`, `Interactive` logon type) with `pythonw.exe`:
- Wait for `tailscale status --json` (`BackendState == "Running"`) before calling `gwb serve`, and retry on transient non-zero exits so boot-time network startup races do not terminate the bridge.
