r"""Documentation tests (Task 30): bilingual README parity and acceptance.md.

The brief requires:

- ``README.md`` and ``README.zh-CN.md`` carry the same section structure
  (equal ``##`` counts) and both list the 12 tools, the 11 subcommand
  names (the ten parser entries plus ``config``'s three actions), the
  release asset name, the Gemini connector registration page, the
  "leave Client ID empty" instruction and the ``LongPathsEnabled``
  troubleshooting hint.
- ``docs/acceptance.md`` has one matrix row per W-01..W-14 item, the
  10-step end-to-end checklist and a known-limitations section.
- The clean-room self-check script exits 0 on the repository.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
README_EN = REPO / "README.md"
README_ZH = REPO / "README.zh-CN.md"
ACCEPTANCE = REPO / "docs" / "acceptance.md"
CLEANROOM = REPO / "scripts" / "check_cleanroom.py"

#: The 12 MCP tools a README must name (design §4 tools/).
TOOLS = (
    "read_file",
    "write_file",
    "edit_file",
    "list_dir",
    "grep_search",
    "find_by_name",
    "run_command",
    "manage_task",
    "execute",
    "poll_execution",
    "cancel_execution",
    "server_info",
    "read_files",
    "project_summary",
)

#: The 11 subcommand names: ten parser entries + config's three actions
#: spelled out ("config show", "config path", "config set").
SUBCOMMANDS = (
    "init",
    "setup",
    "doctor",
    "status",
    "password",
    "url",
    "stop",
    "config",
    "workspace",
    "serve",
    "stdio",
    "config show",
    "config path",
    "config set",
)


def h2_headings(text: str) -> list[str]:
    """The level-2 section titles of a README, in order."""
    return re.findall(r"^## (.+)$", text, flags=re.MULTILINE)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_both_readmes_exist():
    assert README_EN.is_file()
    assert README_ZH.is_file()
    assert ACCEPTANCE.is_file()


def test_readmes_have_the_same_section_count():
    en, zh = h2_headings(read(README_EN)), h2_headings(read(README_ZH))
    assert en and zh
    assert len(en) == len(zh), f"section drift: {len(en)} en vs {len(zh)} zh"


def test_readmes_link_to_each_other():
    assert "README.zh-CN.md" in read(README_EN)
    assert "README.md" in read(README_ZH)


def test_readmes_list_every_tool():
    for name in TOOLS:
        assert f"`{name}`" in read(README_EN), f"README.md misses tool {name}"
        assert f"`{name}`" in read(README_ZH), (
            f"README.zh-CN.md misses tool {name}"
        )


def test_readmes_list_every_subcommand():
    for name in SUBCOMMANDS:
        assert name in read(README_EN), f"README.md misses command {name}"
        assert name in read(README_ZH), f"README.zh-CN.md misses {name}"


def test_readmes_cover_release_asset_and_registration_flow():
    for text, client_id_hint in (
        (read(README_EN), "Client ID"),
        (read(README_ZH), "留空"),
    ):
        assert "gwb-windows-x86_64.exe" in text
        assert "gemini.google.com/customize/connectors" in text
        assert client_id_hint in text
        assert "LongPathsEnabled" in text


def test_acceptance_matrix_has_one_row_per_item():
    rows = re.findall(r"^\|\s*(W-\d{2})", read(ACCEPTANCE), flags=re.MULTILINE)
    assert rows == [f"W-{i:02d}" for i in range(1, 15)], rows


def test_acceptance_checklist_has_ten_steps():
    steps = re.findall(
        r"^- \[[ x]\] \*\*步骤 (\d+)", read(ACCEPTANCE), flags=re.MULTILINE
    )
    assert steps == [str(i) for i in range(1, 11)], steps


def test_acceptance_marks_manual_items_as_pending():
    # W-10 real tunnels and W-12 real terminals need hands-on acceptance.
    assert "待实测" in read(ACCEPTANCE)


def test_acceptance_has_known_limitations_section():
    text = read(ACCEPTANCE)
    assert "## 已知限制" in text
    section = text.split("## 已知限制", 1)[1]
    bullets = [line for line in section.splitlines() if line.startswith("- ")]
    assert len(bullets) >= 10


def test_cleanroom_script_passes_on_the_repository():
    proc = subprocess.run(
        [sys.executable, str(CLEANROOM)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
