# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability (such as a workspace path traversal bypass, sensitive-path blacklist bypass, dangerous-command parser bypass, or OAuth/CSRF flaw), please **do not** open a public GitHub issue.

Instead, report it privately via [GitHub Security Advisories](https://github.com/shiyuanzheng/gemini-win-bridge/security/advisories/new) with:

- A clear description of the issue and the affected component.
- Exact reproduction steps (e.g. the command string, shell mode, or path payload).
- The expected vs. actual behavior.

## Security Model Overview

`gemini-win-bridge` enforces defense-in-depth on Windows:

1. **Workspace whitelist**: File tools normalize paths (resolving symlinks, junctions, 8.3 short names, `subst` drives, `\\?\` prefixes, and case) and reject relative or out-of-root paths.
2. **Sensitive-path blacklist**: Credential directories (`.ssh`, `.aws`, `.gnupg`, `.kube`, `.docker`, `.gemini`, `.azure`, `.git-credentials`, Windows Credentials, and `gwb`'s own config directory) are always blocked, even inside a workspace root.
3. **Dangerous-command interception & `/web` approval**: Commands are parsed per shell grammar (`git-bash`, `powershell`, `cmd`) and require one-time owner approval at `/web` + `Confirm=true` retry. In `stdio` mode, dangerous commands are always refused.
4. **OAuth 2.1 + CSRF**: Remote tunnel modes require OAuth 2.1 authorization with the owner password; `/web` state-changing actions require an authenticated session and CSRF token.

See [docs/acceptance.md](docs/acceptance.md) for known limitations.
