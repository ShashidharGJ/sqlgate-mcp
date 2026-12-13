# Changelog

## 0.1.0 (2026-12-13)

- First release.
- MCP server over stdio, built on the official MCP Python SDK (`mcp` 2.x).
- Tools: `list_tables`, `describe_table`, `sample_rows`, `check_sql`, `run_query`, plus the `schema://overview` resource.
- Every query checked by [sqlgate](https://github.com/ShashidharGJ/sqlgate): read-only, one statement, table allowlist with globs, system catalogs and dangerous functions blocked, optional `SELECT *` ban, row limit.
- Read-only execution per backend: SQLite (`mode=ro` + authorizer), Postgres (read-only transaction, statement timeout, one statement per call with psycopg 3), MySQL/MariaDB (read-only session and transaction), DuckDB (read-only, external access off). Every transaction is rolled back.
- Blocked queries return the rule that fired and how to fix the query.
- JSON-safe results, row limit with a `truncated` flag, per-query timeout, optional JSONL audit log.
- `SQLGATE_MCP_URL` environment variable for the database URL.
- Tested against SQLite, DuckDB and Postgres 16 on Python 3.10 to 3.13.
