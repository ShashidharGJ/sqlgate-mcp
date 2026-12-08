"""The server over the MCP protocol, with the SDK's own client.

"legacy" mode runs the JSON-RPC initialize handshake over in-memory streams; "auto" uses the SDK's
direct in-process path. The stdio test starts the real console entry point as a subprocess.
"""

import sys

import pytest
from conftest import ALLOWED
from mcp import Client, StdioServerParameters

from sqlgate_mcp.server import build_server

TOOLS = {"list_tables", "describe_table", "sample_rows", "check_sql", "run_query"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_list_tools_and_run_query(service, mode):
    async with Client(build_server(service), mode=mode) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert set(tools) == TOOLS
        for tool in tools.values():
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False
            assert tool.description
        assert "200 rows" in tools["run_query"].description
        assert tools["run_query"].input_schema["required"] == ["sql"]
        assert "rows" in tools["run_query"].output_schema["properties"]

        result = await client.call_tool("run_query", {"sql": "SELECT id, name FROM customers ORDER BY id LIMIT 2"})
        assert result.is_error is False
        assert result.structured_content == {
            "columns": ["id", "name"],
            "rows": [[1, "Customer 1"], [2, "Customer 2"]],
            "row_count": 2,
            "truncated": False,
            "elapsed_ms": result.structured_content["elapsed_ms"],
        }

        blocked = await client.call_tool("run_query", {"sql": "DELETE FROM customers"})
        assert blocked.is_error is True
        text = blocked.content[0].text
        assert "rule: read_only" in text and "How to fix:" in text

        overview = await client.read_resource("schema://overview")
        assert "## customers" in overview.contents[0].text

        assert "sqlite" in client.instructions


@pytest.mark.anyio
async def test_stdio_entry_point(db_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "sqlgate_mcp", "--allow", ",".join(ALLOWED), "--max-rows", "5"],
        env={"SQLGATE_MCP_URL": f"sqlite:///{db_path}"},
    )
    async with Client(params) as client:
        assert {t.name for t in (await client.list_tools()).tools} == TOOLS
        result = await client.call_tool("run_query", {"sql": "SELECT id FROM customers"})
        assert result.structured_content["row_count"] == 5
        assert result.structured_content["truncated"] is True
        tables = await client.call_tool("list_tables", {})
        assert "secrets" not in tables.content[0].text
