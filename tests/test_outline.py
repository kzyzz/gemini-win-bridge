"""Tests for B-10: code_outline tool and project_summary IncludeOutline."""

from __future__ import annotations

import json

import pytest

from gwb.config import Config
from gwb.context import make_context
from gwb.server.app import READONLY_TOOLS, build_server


@pytest.mark.anyio
async def test_code_outline_python_and_js_and_limits(ws):
    py_file = ws / "sample.py"
    py_file.write_text(
        "@dataclass\n"
        "class Outer:\n"
        "    class Inner:\n"
        "        async def fetch(self, url, *args, **kwargs):\n"
        "            return url\n"
        "\n"
        "    @staticmethod\n"
        "    def helper(x):\n"
        "        return x + 1\n",
        encoding="utf-8",
    )
    js_file = ws / "app.ts"
    js_file.write_text(
        "// comment function fake() {}\n"
        "export class Widget {\n"
        "}\n"
        "export async function loadData(id: string) {\n"
        "  return id;\n"
        "}\n"
        "const renderItem = (x: number) => x * 2;\n",
        encoding="utf-8",
    )

    cfg = Config(workspace=[str(ws)])
    ctx = make_context(cfg)
    _, disp = build_server(ctx)

    # Python AST outline
    b_py, err_py = await disp.call("code_outline", {"Path": str(py_file)})
    assert not err_py
    txt_py = b_py[0]["text"]
    assert "2: @dataclass class Outer" in txt_py
    assert "3: class Inner" in txt_py
    assert "4: async def fetch(self, url, *args, **kwargs)" in txt_py
    assert "8: @staticmethod def helper(x)" in txt_py

    # JS/TS conservative line-level outline
    b_js, err_js = await disp.call("code_outline", {"Path": str(js_file)})
    assert not err_js
    txt_js = b_js[0]["text"]
    assert "2: export class Widget" in txt_js
    assert "4: export async function loadData" in txt_js
    assert "7: const renderItem" in txt_js
    assert "fake" not in txt_js

    # >200 symbols truncation
    many_py = ws / "many.py"
    many_py.write_text(
        "\n".join(f"def fn_{i}(): pass" for i in range(220)),
        encoding="utf-8",
    )
    b_many, err_many = await disp.call("code_outline", {"Path": str(many_py)})
    assert not err_many
    assert "truncated: >200 symbols" in b_many[0]["text"]

    # Registered in readonly endpoint
    assert "code_outline" in READONLY_TOOLS

    # project_summary IncludeOutline=True
    b_sum, err_sum = await disp.call(
        "project_summary", {"Path": str(ws), "IncludeOutline": True}
    )
    assert not err_sum
    data = json.loads(b_sum[0]["text"])
    assert "outline" in data
    assert "sample.py" in data["outline"]
    assert "app.ts" in data["outline"]
