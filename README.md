# sqlgate-mcp

[![CI](https://github.com/ShashidharGJ/sqlgate-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/ShashidharGJ/sqlgate-mcp/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/sqlgate-mcp)](https://pypi.org/project/sqlgate-mcp/)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![MCP](https://img.shields.io/badge/MCP-server-8A2BE2)](https://modelcontextprotocol.io)

**Give Claude, Cursor or any MCP client read-only SQL access to your database, with guardrails.** Every query is checked by [sqlgate](https://github.com/ShashidharGJ/sqlgate) (read-only, table allowlist, dangerous-function block, row limit) and then run in a read-only transaction. It works with any SQLAlchemy URL: SQLite, Postgres, MySQL, DuckDB, Snowflake, BigQuery, SQL Server and more.

```text
You:     Which product category made the most money from completed orders?
Claude:  list_tables -> describe_table(order_items) -> run_query(SELECT p.category, SUM(...) ...)
         Tech: 8,393.93 in completed-order revenue, just ahead of Outdoor at 8,325.25.
```

## Why

SQL written by an LLM is untrusted input. The model can be confused, or steered by text hidden in your own data (prompt injection), into running `DROP TABLE`, reading `pg_shadow`, calling `pg_sleep(9999)` or reading files with DuckDB's `read_csv('/etc/passwd')`.

Most database MCP servers either allow writes, or rely on one thing only: the database user's permissions. Permissions are the right foundation, but they are often broader than intended, and when a query fails the model gets a raw driver error it can't do much with. sqlgate-mcp puts two more checks in front of the database and returns errors written for the model to act on.

## How it works: three layers

```text
  MCP client (Claude, Cursor, ...)
        |  run_query("SELECT ...")
        v
  1. sqlgate static check            parses the SQL into a syntax tree, then:
     (before anything runs)          one statement, SELECT only, allowed tables only,
                                     no system catalogs, no file/network/sleep functions,
                                     optional SELECT * ban, LIMIT added or lowered
        |  blocked? -> error naming the rule and how to fix the query
        v
  2. read-only execution             SQLite: file opened mode=ro + authorizer
     (per backend)                   Postgres: SET TRANSACTION READ ONLY + statement_timeout
                                     MySQL: read-only session and transaction + max_execution_time
                                     DuckDB: read_only=True, external access off, config locked
                                     always rolled back, never committed
        v
  3. read-only database user         your GRANTs: the only layer that is a guarantee
        v
  rows -> JSON-safe values -> {columns, rows, row_count, truncated, elapsed_ms}
```

Layer 1 stops nearly every mistake and injection attempt before it reaches the database. Layer 2 holds if a query gets past layer 1. Layer 3 is the guarantee, so set it up (see [Security model](#security-model)).

## Quickstart (about a minute)

You need [uv](https://docs.astral.sh/uv/). Build the demo database: a small shop with customers, products, orders and order items, plus an `employees` table with salaries that stays out of reach.

```bash
curl -sO https://raw.githubusercontent.com/ShashidharGJ/sqlgate-mcp/main/examples/make_demo_db.py
python3 make_demo_db.py
# Wrote /path/to/demo.db: 120 customers, 30 products, 400 orders, 868 order_items, 12 employees
```

Add it to Claude Code (other clients below):

```bash
claude mcp add shop -e SQLGATE_MCP_URL=sqlite:///$PWD/demo.db -- \
  uvx --from git+https://github.com/ShashidharGJ/sqlgate-mcp sqlgate-mcp \
  --allow customers,products,orders,order_items
```

Then ask Claude something like "Who are our top 5 customers by total spend?" or "Show me employee salaries" (that one is refused: `employees` is not on the allowlist).

Once sqlgate-mcp is on PyPI, `uvx --from git+https://github.com/ShashidharGJ/sqlgate-mcp sqlgate-mcp` shortens to `uvx sqlgate-mcp`.

<details>
<summary>Try it without an MCP client</summary>

From a clone, [`examples/smoke_test.py`](examples/smoke_test.py) starts the server over stdio, exactly as a client would, and prints a few tool calls, including two refused ones:

```bash
python examples/make_demo_db.py
uv run python examples/smoke_test.py demo.db
```

```text
> run_query: SELECT name, salary FROM employees
Error executing tool run_query: Query blocked by sqlgate (rule: table): Table `employees` is not in the allowed list (customers, products, orders, order_items).
How to fix: Query only tables returned by list_tables, using the names it gives.
```

</details>

## Client setup

Use an absolute path in SQLite and DuckDB URLs (`sqlite:////Users/me/demo.db`, four slashes): clients start the server from a directory you don't control. Putting the URL in `env` as `SQLGATE_MCP_URL` keeps passwords out of the argument list.

**Claude Desktop.** Edit `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/`, Windows: `%APPDATA%\Claude\`) and restart Claude:

```json
{
  "mcpServers": {
    "shop": {
      "command": "uvx",
      "args": [
        "--from", "git+https://github.com/ShashidharGJ/sqlgate-mcp",
        "sqlgate-mcp",
        "--allow", "customers,products,orders,order_items"
      ],
      "env": { "SQLGATE_MCP_URL": "sqlite:////absolute/path/to/demo.db" }
    }
  }
}
```

If Claude Desktop can't find `uvx`, replace `"uvx"` with the full path from `which uvx`.

**Claude Code.**

```bash
claude mcp add shop -e SQLGATE_MCP_URL=postgresql+psycopg://reader:secret@db.internal/shop -- \
  uvx --with "psycopg[binary]" --from git+https://github.com/ShashidharGJ/sqlgate-mcp sqlgate-mcp \
  --allow public --max-rows 500
```

**Cursor.** Add the same `mcpServers` block as Claude Desktop to `~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project).

**After the PyPI release**, every `uvx --from git+https://github.com/ShashidharGJ/sqlgate-mcp sqlgate-mcp` above becomes `uvx sqlgate-mcp`, and drivers can come from extras: `uvx --from "sqlgate-mcp[postgres]" sqlgate-mcp`.

## Tools

| Tool | What it returns | Limits |
|---|---|---|
| `list_tables()` | `{tables, views}` the allowlist permits, named the way SQL should refer to them | System schemas are never listed |
| `describe_table(table)` | Columns (name, type, nullable, default, comment), primary key, foreign keys | Allowed tables only; foreign keys to tables the model can't query are hidden |
| `sample_rows(table, n=5)` | The first `n` rows, in the same shape as `run_query` | `n` is capped at 20 (and at `--max-rows`); goes through the same guard |
| `check_sql(sql)` | sqlgate's verdict: `{ok, rule, reason, hint, tables}` | Runs nothing |
| `run_query(sql)` | `{columns, rows, row_count, truncated, elapsed_ms}` | One SELECT; `--max-rows` rows; `--timeout` seconds; text cells cut at 4,000 characters |
| resource `schema://overview` | Markdown summary of every allowed table: columns, types, keys, relationships | First 100 tables |

All tools carry read-only, non-destructive MCP annotations, and their descriptions state the dialect and limits so the model writes the right SQL the first time.

A blocked query comes back as a tool error that names the rule and the fix, which is usually enough for the model to correct itself on the next call:

```text
Query blocked by sqlgate (rule: read_only): Only read-only SELECT queries are allowed, got DELETE.
How to fix: The server is read-only. Rewrite it as a single SELECT; WITH, joins, subqueries and UNION are fine.
```

Values are converted to JSON that any client can parse: decimals become numbers when that is lossless and strings otherwise, integers beyond 2^53 become strings (JavaScript would round them), dates become ISO 8601, bytes become `0x...` hex, UUIDs and IP addresses become strings, and Postgres arrays and JSON stay nested.

## Configuration

```bash
sqlgate-mcp --url URL [--allow SCHEMA_OR_TABLE ...] [--max-rows 200] [--timeout 15] \
            [--deny-select-star] [--audit-log PATH] [--dialect NAME]
```

| Flag | Default | What it does |
|---|---|---|
| `--url URL` | `$SQLGATE_MCP_URL` | Any [SQLAlchemy URL](https://docs.sqlalchemy.org/en/20/core/engines.html#database-urls). The env var keeps credentials out of client config arguments. |
| `--allow SCHEMA_OR_TABLE` | everything the DB user can read | Repeatable; comma-separated lists and glob patterns work: `--allow public`, `--allow sales.orders,sales.customers`, `--allow "mart.fct_*"`. A bare name that matches a schema means the whole schema; any other bare name is a table in the default schema (`orders` becomes `public.orders` on Postgres). |
| `--max-rows N` | 200 | Most rows a query returns. A `LIMIT` is added, or a bigger one lowered, and `truncated` says whether there were more. |
| `--timeout SECONDS` | 15 | Per-query timeout, `0` to disable. Server-side on Postgres, MySQL and Snowflake; client-side on SQLite and DuckDB. |
| `--deny-select-star` | off | Block `SELECT *` so the model lists columns (cheaper on columnar warehouses). `sample_rows` still works. |
| `--audit-log PATH` | off | Append one JSON line per tool call. |
| `--dialect NAME` | from the URL | [sqlglot dialect](https://sqlglot.com/sqlglot/dialects.html) to parse with, if the URL's backend maps to the wrong one. |

The audit log records what the model ran and what happened (two lines from the demo database):

```json
{"ts": "2026-12-21T14:14:37.168+00:00", "tool": "run_query", "sql": "SELECT id, order_date, status FROM orders", "executed_sql": "SELECT id, order_date, status FROM orders LIMIT 201", "ok": true, "row_count": 200, "truncated": true, "elapsed_ms": 3.0}
{"ts": "2026-12-21T14:14:37.168+00:00", "tool": "run_query", "sql": "DROP TABLE customers", "ok": false, "rule": "read_only", "reason": "Only read-only SELECT queries are allowed, got DROP."}
```

The server asks for one row more than `--max-rows` (hence `LIMIT 201`) to know whether the result was truncated. The log holds SQL text, which can include literal values from your data, so store it accordingly.

## Security model

**Layer 1, sqlgate**, parses each query with [sqlglot](https://github.com/tobymao/sqlglot) for the database's dialect and checks the syntax tree: exactly one statement; only `SELECT` (with CTEs, joins, subqueries, `UNION`); only allowlisted tables; no `information_schema`, `pg_catalog`, `sqlite_master` and friends; no per-dialect dangerous functions (`pg_read_file`, `dblink`, `pg_sleep`, `LOAD_FILE`, `read_csv`, `EXTERNAL_QUERY`, `OPENROWSET`, ...). See sqlgate's [rule table](https://github.com/ShashidharGJ/sqlgate#what-it-blocks).

**Layer 2, read-only execution**, is independent of layer 1. The tests check it by sending writes straight to the executor with the guard skipped.

- **SQLite.** The file is opened with `mode=ro` and a SQLite authorizer that allows only reads. `mode=ro` alone is not enough: in testing it still let `ATTACH` create a new database file, and `PRAGMA query_only` didn't stop `VACUUM INTO` from writing a copy of the database. The authorizer blocks both.
- **Postgres.** Every query runs inside `SET TRANSACTION READ ONLY` with `SET LOCAL statement_timeout`, and is always rolled back. With psycopg 3 (`postgresql+psycopg://`) the query goes over the extended protocol, where the server accepts exactly one statement. Over the simple protocol, `COMMIT; DELETE FROM t` ends the read-only transaction and the `DELETE` runs (verified against Postgres 16). psycopg2 always uses the simple protocol, so the server logs a warning at startup if you use it.
- **MySQL / MariaDB.** `SET SESSION TRANSACTION READ ONLY` plus `START TRANSACTION READ ONLY`. The session setting is there because DDL commits implicitly, which would otherwise end a read-only transaction. PyMySQL and mysqlclient refuse several statements per call unless you enable it, so keep it off.
- **DuckDB.** Opened with `read_only=True`, `enable_external_access=false` (no files, network or extensions) and `lock_configuration=true` (so a query can't switch it back).
- **Everything else** (Snowflake, BigQuery, SQL Server, ...): the transaction is rolled back, never committed, but a rollback does not undo DDL and some engines have no transactions at all. On these backends layer 3 is all you have beyond layer 1.

**Layer 3, a read-only database user**, is the only layer that is a guarantee. For Postgres:

```sql
CREATE ROLE sqlgate_reader LOGIN PASSWORD 'change-me';
ALTER ROLE sqlgate_reader SET default_transaction_read_only = on;
ALTER ROLE sqlgate_reader SET statement_timeout = '30s';
GRANT CONNECT ON DATABASE shop TO sqlgate_reader;
GRANT USAGE ON SCHEMA public TO sqlgate_reader;
GRANT SELECT ON public.customers, public.orders TO sqlgate_reader;
-- or the whole schema: GRANT SELECT ON ALL TABLES IN SCHEMA public TO sqlgate_reader;
```

Then connect as that role: `SQLGATE_MCP_URL=postgresql+psycopg://sqlgate_reader:change-me@host/shop`. For BigQuery, use a service account with only the BigQuery Data Viewer and BigQuery Job User roles. For Snowflake, a role with `USAGE` on the warehouse and `SELECT` on the schemas you allow.

**What this does not protect against.** sqlgate is static analysis, not a sandbox.

- A view or function in an allowed schema with side effects is invisible to layer 1. Layer 2 stops its writes on the backends above; elsewhere only grants do.
- The row limit caps what comes back, not what the database scans. The timeout bounds the time; on BigQuery, also cap bytes billed on the project or service account.
- The allowlist works on tables, not columns. To hide a column, give the model a view without it, or use column-level grants.
- Whatever the model reads goes to your LLM provider, and rows can contain text that tries to instruct the model. Read-only access limits what such text can make it do, but choose the tables you expose with that in mind.

Found a bypass? Please report it privately, see [SECURITY.md](SECURITY.md).

## Example conversation

Illustrative: the tool calls are the ones a model makes against the demo database and the numbers are what those queries return there, but the wording of replies will vary.

> **You:** Which countries bring in the most revenue from completed orders?
>
> *Claude calls* `list_tables()`, *then* `describe_table("orders")` *and* `describe_table("order_items")`, *then:*
>
> `run_query("SELECT c.country, ROUND(SUM(i.quantity * i.unit_price), 2) AS revenue FROM orders o JOIN customers c ON c.id = o.customer_id JOIN order_items i ON i.order_id = o.id WHERE o.status = 'completed' GROUP BY c.country ORDER BY revenue DESC")`
>
> **Claude:** The US leads with 5,142.79, followed by Japan (4,161.41) and Germany (4,096.34). The full ranking of all ten countries is below.
>
> **You:** And what do our engineers earn?
>
> *Claude calls* `run_query("SELECT name, salary FROM employees WHERE department = 'Engineering'")` *and gets back* `Query blocked by sqlgate (rule: table) ...`
>
> **Claude:** I can't see an employees table on this connection. I can only query customers, products, orders and order_items.

## Supported databases

Install the driver next to the server, for example `uvx --with "psycopg[binary]" ...`. "Tested" means the test suite runs against that backend, including the layer 2 checks with the guard skipped.

| Database | URL | Driver | Layer 2 (read-only) | Timeout | Tested |
|---|---|---|---|---|---|
| SQLite | `sqlite:////abs/path/shop.db` | built in | `mode=ro` + authorizer | client-side | Yes |
| DuckDB | `duckdb:////abs/path/data.duckdb` | `duckdb duckdb-engine` | `read_only`, external access off, config locked | client-side | Yes |
| PostgreSQL | `postgresql+psycopg://user:pw@host/db` | `psycopg[binary]` | read-only transaction, one statement per call | `statement_timeout` | Yes, Postgres 16 |
| MySQL, MariaDB | `mysql+pymysql://user:pw@host/db` | `pymysql` | read-only session and transaction | `max_execution_time` / `max_statement_time` | No |
| Snowflake | `snowflake://user:pw@account/db/schema?warehouse=wh` | `snowflake-sqlalchemy` | rollback only | `STATEMENT_TIMEOUT_IN_SECONDS` | No |
| BigQuery | `bigquery://project/dataset` | `sqlalchemy-bigquery` | none (no transactions) | none | No |
| SQL Server | `mssql+pyodbc://user:pw@dsn` | `pyodbc` | rollback only | none | No |
| Redshift, Trino, Oracle, ClickHouse, Databricks, Athena, ... | their SQLAlchemy URL | their SQLAlchemy dialect | rollback only | none | No |

The SQL dialect sqlgate parses with comes from the URL (`postgresql` maps to `postgres`, `mssql` to `tsql`, and so on); `--dialect` overrides it. On DuckDB, sqlgate-mcp reads the schema through DuckDB's own catalog functions, because duckdb-engine's SQLAlchemy introspection fails on current versions.

## Related projects

- [sqlgate](https://github.com/ShashidharGJ/sqlgate): the guard library behind layer 1. Use it directly if you are building your own agent tool rather than an MCP server.
- [bigquery-agent](https://github.com/ShashidharGJ/bigquery-agent): a read-only BigQuery analyst agent with an execution-accuracy eval, where sqlgate started.

## Roadmap

Good first issues:

1. **Streamable HTTP transport**, so one server can be shared by a team, with authentication.
2. **Per-tool and column-level allowlists**: for example, let `sample_rows` see fewer tables than `run_query`, or hide columns such as `email`.
3. **BigQuery cost estimate**: dry-run each query and refuse it above a byte limit (sqlgate already has `dry_run_cap`).
4. **MySQL and SQL Server CI jobs** with service containers, so those backends can move to "Tested".
5. **An `explain_query` tool** that returns the query plan, so the model can check cost before running a query.

## Contributing

Issues and pull requests are welcome, especially bypasses, false positives and backend support. See [CONTRIBUTING.md](CONTRIBUTING.md) for setup.

## License

MIT, see [LICENSE](LICENSE).
