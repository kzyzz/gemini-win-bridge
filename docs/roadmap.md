# Roadmap (`v0.2.0`)

Based on `v0.1.1` real-world Windows acceptance and Gemini Web usage, `v0.2.0` focuses on reducing connection/approval friction and maximizing single-turn tool efficiency.

## P0 · OAuth Token Persistence (Windows DPAPI)

- **Problem**: Access and refresh tokens in `BridgeProvider` currently live in memory only, so every `gwb serve` restart forces Gemini Web to re-authorize with the owner password.
- **Plan**:
  - Persist issued tokens encrypted with the current Windows user's DPAPI key (`CryptProtectData` / `CryptUnprotectData` via `ctypes.windll.crypt32`, zero new dependencies) in `%USERPROFILE%\.gemini-win-bridge\tokens.dat` (respecting `GWB_CONFIG_DIR`).
  - Automatically invalidate persisted tokens when the owner password is rotated (`gwb password`) or a client/token is revoked.
  - Keep `local` mode unauthenticated as before.

## P1 · Windows Toast Notification for Dangerous-Command Approvals

- **Problem**: When `run_command` blocks a dangerous command, the owner has to notice the refusal in Gemini and manually open `/web` to approve it.
- **Plan**:
  - Trigger a lightweight, non-blocking Windows Toast notification when a new pending approval is created.
  - Clicking the notification opens the local `/web` approval page directly so the owner can review the exact command and approve/deny with minimal context switching.

## P2 · High-Efficiency Composite Read-Only Tools

- **Problem**: Gemini Web enforces a tight per-turn tool-call budget; sequential `list_dir` / `read_file` calls can hit the limit before finishing exploration.
- **Plan**:
  - Add `read_files` (batched multi-file read within a single call, respecting the same workspace whitelist, sensitive-path blacklist, and total byte cap) with `read_only_hint=True`.
  - Add `project_summary` (compact directory tree + optional `git status` / key metadata in one call) with `read_only_hint=True`.
  - Keep Code Mode (`execute`) as the primary batching escape hatch for custom multi-step logic.
