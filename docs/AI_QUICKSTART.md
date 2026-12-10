# GeminiWinBridge (`gwb`) — Quick Reference

> Based on [shiyuanzheng/gemini-win-bridge](https://github.com/shiyuanzheng/gemini-win-bridge) (`syen`, [MIT License](../LICENSE)).

Windows-native MCP bridge connecting Gemini Web (`gemini.google.com`) or local MCP clients to approved Windows workspaces.

## Setup & Run

```powershell
pip install -e .
gwb init --workspace D:\code --connect tailscale   # or: local | cloudflare | public
gwb doctor
gwb serve                                          # gwb status | gwb stop
```

- `GWB_CONFIG_DIR`: overrides `%USERPROFILE%\.gemini-win-bridge` (stores `config.json`, `auth.json`, `clients.json`, `tokens.dat`, `audit/` — never commit).
- `GWB_NO_DESKTOP_PROMPT=1`: disables native Windows `MessageBoxW` inline confirmation and falls back to `/web`.

## Key Modules

- `src/gwb/server/{app.py,http_app.py}`: MCP server (18 tools), Starlette StreamableHTTP (`session_idle_timeout=7200`), OAuth 2.1, `/web`, `/healthz`.
- `src/gwb/tools/`: `file_tools.py`, `search_tools.py`, `command_tools.py` (`git-bash`/`powershell`/`cmd`), `codemode_tools.py` (`execute`), `info_tools.py` (`server_info` + `system_overview`).
- `src/gwb/security/` & `src/gwb/files/`: AST command guard (`guard.py`), `PathGuard` credential/sensitive-path exclusions (`access.py`).
- `src/gwb/web/`: `/web` console (`pages.py`), `/web/authorize` (`oauth_pages.py`), Windows `MessageBoxW` + Toast (`notify.py`).

## Permission Modes (`permissionMode`)

- `default`: workspace reads/writes & safe commands run directly; dangerous commands pop a native Windows Yes/No dialog (executes immediately on Yes).
- `auto`: also auto-allows bounded deletes inside workspace.
- `review`: requires approval for every write & command.
- `turbo`: skips command prompts for 30 minutes (`TURBO_TTL_S`), then reverts to `default`.
