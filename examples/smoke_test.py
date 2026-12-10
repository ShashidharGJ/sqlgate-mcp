"""Start sqlgate-mcp over stdio, the way Claude Desktop or Cursor would, and print a few tool calls.

    python examples/make_demo_db.py
    uv run python examples/smoke_test.py demo.db

Exits non-zero if anything is off, so CI uses it as an end-to-end check.
"""

from __future__ import annotations

import sys
from pathlib import Path

import anyio
from mcp import Client, StdioServerParameters

ALLOW = "customers,products,orders,order_items"
TOOLS = {"list_tables", "describe_table", "sample_rows", "check_sql", "run_query"}


def show(title: str, text: str) -> None:
    print(f"\n> {title}\n{text}")


async def main(db: Path) -> None:
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "sqlgate_mcp", "--url", f"sqlite:///{db.resolve()}", "--allow", ALLOW, "--max-rows", "20"],
    )
    async with Client(server) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        show("tools", ", ".join(sorted(tools)))
        assert tools == TOOLS, tools

        tables = await client.call_tool("list_tables", {})
        show("list_tables", tables.content[0].text)
        assert "employees" not in tables.content[0].text

        sql = (
            "SELECT p.category, ROUND(SUM(i.quantity * i.unit_price), 2) AS revenue "
            "FROM order_items i JOIN products p ON p.id = i.product_id "
            "JOIN orders o ON o.id = i.order_id WHERE o.status = 'completed' "
            "GROUP BY p.category ORDER BY revenue DESC"
        )
        revenue = await client.call_tool("run_query", {"sql": sql})
        show(f"run_query: {sql}", revenue.content[0].text)
        assert not revenue.is_error and revenue.structured_content["row_count"] == 5

        for bad in ("SELECT name, salary FROM employees", "DELETE FROM orders"):
            refused = await client.call_tool("run_query", {"sql": bad})
            show(f"run_query: {bad}", refused.content[0].text)
            assert refused.is_error and "How to fix" in refused.content[0].text

        overview = await client.read_resource("schema://overview")
        show("resource schema://overview (first lines)", "\n".join(overview.contents[0].text.splitlines()[:8]))
    print("\nsmoke test passed")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python examples/smoke_test.py path/to/demo.db")
    anyio.run(main, Path(sys.argv[1]))
