"""Tool↔schema drift guard.

Pins every registered tool's input-schema surface (parameter names, types,
required/optional, defaults) to the checked-in ``docs/tool-schema-matrix.md``.
The doc is rendered from the live server by ``unifi_mcp._schema.render_matrix``;
this test rebuilds the live server, renders the same string, and asserts the
file matches byte-for-byte. Any signature change — a parameter added, removed,
renamed, retyped, or re-defaulted — fails here until the matrix is regenerated
with ``scripts/gen_schema_matrix.py``.

The complementary ``test_tool_inventory.py`` pins tool *counts*; this pins their
*shapes*.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from unifi_mcp._schema import (
    MATRIX_PATH,
    NO_PARAMS,
    render_matrix,
    render_param,
    render_signature,
    render_type,
)
from unifi_mcp.config import UniFiConfig, UniFiMode
from unifi_mcp.server import create_server

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fastmcp.tools import Tool

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCHEMA_HEADER = "| Tool | Mode | Parameters |"
_SCHEMA_TABLES = {(api, ""): _SCHEMA_HEADER for api in ("Network API", "Protect API", "Site Manager API")}
_ENDPOINT_TABLES = {
    ("1. Site Manager API", ""): "| Method | Path | Tier | Disposition | Tool / reason |",
    ("2. Protect Integration API", "Covered"): "| Method | Path | Disposition | Tool(s) |",
    ("3. Network API", "3a. Legacy controller paths we call"): "| Method | Path (+ cmd) | Tool(s) |",
    ("3. Network API", "3b. Official Network Integration API"): "| Method | Path | Disposition | Tool / note |",
}


async def _list_all_tools() -> Sequence[Tool]:
    cfg = UniFiConfig(
        _env_file=None,
        unifi_mode=UniFiMode.READWRITE,
        unifi_network_api="net",
        unifi_protect_api="prot",
        unifi_site_manager_api="sm",
    )
    return await create_server(cfg).list_tools()


def _table_names(table: str, header: str) -> list[str]:
    lines = table.splitlines()
    assert lines[0] == header
    width = header.count("|") - 1
    assert len(lines) > 2, header
    assert re.fullmatch(rf"\|(?:\s*:?-+:?\s*\|){{{width}}}", lines[1]), header
    names = []
    for row in lines[2:]:
        cells = re.split(r"(?<!\\)\|", row.strip())
        assert len(cells) == width + 2, row
        assert cells[0] == cells[-1] == "", row
        if header == _SCHEMA_HEADER:
            tool = re.fullmatch(r"`(unifi_\w+)`", cells[1].strip())
            assert tool, row
            names.append(tool[1])
        else:
            # Endpoint cells can include multiple tools, calls with arguments, or just a gap explanation.
            names.extend(re.findall(r"`(unifi_\w+)(?:\([^`]*\))?`", cells[-2]))
    assert names, f"No tool names under {header}"
    return names


def _matrix_names(text: str, tables: dict[tuple[str, str], str]) -> list[str]:
    remaining = tables.copy()
    names = []
    section = subsection = ""
    for block in re.split(r"\n\s*\n", text):
        if block.startswith("## "):
            section, subsection = block[3:].partition(" (")[0], ""
        elif block.startswith("### "):
            subsection = block[4:].partition(" (")[0]
        elif block.startswith("|") and "| Tool" in block.splitlines()[0]:
            key = section, subsection
            assert key in remaining, f"Unexpected or duplicate tool table in {key}"
            names.extend(_table_names(block, remaining.pop(key)))
    assert not remaining, f"Missing tool tables in {list(remaining)}"
    return names


def test_endpoint_and_schema_tools_match() -> None:
    rows = _matrix_names((_REPO_ROOT / MATRIX_PATH).read_text(encoding="utf-8"), _SCHEMA_TABLES)
    duplicates = sorted(name for name, count in Counter(rows).items() if count > 1)
    assert not duplicates, f"Duplicate schema tools: {duplicates}"
    coverage = (_REPO_ROOT / "docs/api-coverage-matrix.md").read_text(encoding="utf-8")
    schema, endpoints = set(rows), set(_matrix_names(coverage, _ENDPOINT_TABLES))
    assert schema == endpoints, (
        f"Endpoint tools missing={sorted(schema - endpoints)}, extra={sorted(endpoints - schema)}"
    )


class TestMatrixMatchesLiveSchemas:
    """The checked-in matrix must equal a fresh render of the live tools."""

    async def test_doc_is_byte_for_byte_current(self):
        expected = render_matrix(await _list_all_tools())
        actual = (_REPO_ROOT / MATRIX_PATH).read_text(encoding="utf-8")
        assert actual == expected, (
            "docs/tool-schema-matrix.md is stale — regenerate with `python scripts/gen_schema_matrix.py`."
        )

    async def test_every_tool_has_a_row(self):
        text = (_REPO_ROOT / MATRIX_PATH).read_text(encoding="utf-8")
        missing = [tool.name for tool in await _list_all_tools() if f"`{tool.name}`" not in text]
        assert missing == [], f"Tools absent from the schema matrix: {missing}"

    async def test_allowlisted_values_are_schema_enums(self):
        tools = {tool.name: tool for tool in await _list_all_tools()}
        expected = {
            "unifi_site_manager_get_isp_metrics": ("metric_type", ["5m", "1h"]),
            "unifi_site_manager_query_isp_metrics": ("metric_type", ["5m", "1h"]),
            "unifi_protect_set_recording_mode": (
                "mode",
                ["always", "motion", "never", "schedule"],
            ),
        }
        for name, (parameter, values) in expected.items():
            assert tools[name].parameters["properties"][parameter]["enum"] == values


class TestRendererSemantics:
    """Lock the rendering contract the matrix and test both depend on."""

    def test_required_param(self):
        assert render_param("mac", {"type": "string"}, required=True) == "mac: string"

    def test_optional_param_with_default(self):
        spec = {"type": "integer", "default": 60}
        assert render_param("minutes", spec, required=False) == "minutes?: integer = 60"

    def test_nullable_union_type(self):
        spec = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}
        assert render_param("subnet", spec, required=False) == "subnet?: string | null = null"

    def test_array_and_enum_types(self):
        assert render_type({"type": "array", "items": {"type": "string"}}) == "array<string>"

    def test_enum_renders_allowed_values(self):
        assert render_type({"enum": ["5m", "1h"]}) == '"5m" | "1h"'
        assert render_type({"type": "string", "enum": ["a", "b"]}) == '"a" | "b"'
        assert render_type({"enum": [1, 2]}) == "1 | 2"

    def test_empty_enum_falls_back_to_type(self):
        assert render_type({"enum": []}) == "any"
        assert render_type({"enum": [], "type": "string"}) == "string"

    def test_untyped_param_is_any(self):
        assert render_type({}) == "any"

    def test_no_params(self):
        assert render_signature({}) == NO_PARAMS
        assert render_signature({"properties": {}}) == NO_PARAMS
