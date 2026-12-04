# Contributing to gemini-win-bridge

Thank you for your interest in contributing to `gemini-win-bridge`!

## Development Setup

Requirements: Windows 10/11, Python 3.12+, [uv](https://docs.astral.sh/uv/), and Git for Windows.

```powershell
git clone https://github.com/shiyuanzheng/gemini-win-bridge.git
cd gemini-win-bridge
uv sync
```

## Running Tests & Checks

```powershell
# Run the full test suite
uv run pytest -q

# Run the clean-room repository check
uv run python scripts/check_cleanroom.py

# Build and smoke-test the standalone executable
uv run python scripts/build_exe.py
uv run python scripts/smoke_exe.py dist/gwb.exe
```

## Pull Request Guidelines

- Keep changes focused and include tests for new behavior or bug fixes.
- Ensure `uv run pytest -q` passes before opening a PR.
- If you add or rename CLI subcommands, MCP tools, or README sections, keep `README.md` and `README.zh-CN.md` in sync (`tests/test_docs.py` verifies parity).
- Never commit secrets, personal config files (`%USERPROFILE%\.gemini-win-bridge`), or temporary test directories.

## License

By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
