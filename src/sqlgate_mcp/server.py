"""MCP wiring: registers the service's tools and the schema resource on an MCPServer."""

from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__
from .models import CheckResult, QueryResult, TableInfo, TableList
from .service import SAMPLE_MAX_ROWS, SqlGateService

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

TableName = Annotated[str, Field(description="A table or view name exactly as list_tables returns it.")]
Sql = Annotated[str, Field(description="One SQL SELECT statement.")]


def build_server(service: SqlGateService) -> MCPServer:
    d = service.db.dialect
    max_rows = service.max_rows
    rules = "no writes, no system catalogs, no file/network/sleep functions, one statement per call"
    if service.policy.deny_select_star:
        rules += ", no SELECT *"

    server = MCPServer(
        name="sqlgate-mcp",
        title="sqlgate SQL (read-only)",
        version=__version__,
        instructions=service.instructions(),
        website_url="https://github.com/ShashidharGJ/sqlgate-mcp",
        log_level="WARNING",
    )

    @server.tool(
        title="List tables",
        annotations=READ_ONLY,
        description="List the tables and views you are allowed to query. Returns {tables, views}: names to use in "
        "SQL. Call this first.",
    )
    def list_tables() -> TableList:
        return service.list_tables()

    @server.tool(
        title="Describe table",
        annotations=READ_ONLY,
        description="Describe one table or view: columns (name, type, nullable, default, comment), primary key and "
        "foreign keys. Only works for names returned by list_tables.",
    )
    def describe_table(table: TableName) -> TableInfo:
        return service.describe_table(table)

    @server.tool(
        title="Sample rows",
        annotations=READ_ONLY,
        description=f"Return the first n rows of a table (default 5, max {SAMPLE_MAX_ROWS}) to see real values "
        "and formats before writing a query. Same result shape as run_query.",
    )
    def sample_rows(
        table: TableName,
        n: Annotated[int, Field(description=f"Rows to return, 1 to {SAMPLE_MAX_ROWS}.")] = 5,
    ) -> QueryResult:
        return service.sample_rows(table, n)

    @server.tool(
        title="Check SQL",
        annotations=READ_ONLY,
        description="Check a query against this server's rules without running it. Returns {ok, rule, reason, "
        "hint, tables}: when ok is false, rule says which check failed and hint says how to fix the query.",
    )
    def check_sql(sql: Sql) -> CheckResult:
        return service.check_sql(sql)

    @server.tool(
        title="Run query",
        annotations=READ_ONLY,
        description=f"Run one read-only SELECT ({d} SQL) and return {{columns, rows, row_count, truncated, "
        f"elapsed_ms}}. At most {max_rows} rows come back (a LIMIT is added if missing); truncated=true means "
        f"there were more, so aggregate or filter. Times out after {service.db.timeout:g}s. Only tables from "
        f"list_tables; {rules}. A blocked query returns an error naming the rule and how to fix it.",
    )
    def run_query(sql: Sql) -> QueryResult:
        return service.run_query(sql)

    @server.resource(
        "schema://overview",
        name="schema-overview",
        title="Database schema overview",
        description="Markdown summary of every table you can query: columns, types, keys and relationships.",
        mime_type="text/markdown",
    )
    def schema_overview() -> str:
        return service.schema_overview()

    return server
