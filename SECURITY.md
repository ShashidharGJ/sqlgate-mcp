# Security policy

sqlgate-mcp sits between an LLM and your database. It has three layers: the sqlgate static check, a read-only connection or transaction, and the database user's own permissions. Only the last one is a guarantee, so always connect as a read-only user (see "Security model" in the README).

## Reporting a vulnerability

Please report privately through **GitHub → Security → Report a vulnerability** on this repository, not in a public issue, if you find any of these:

- SQL that a tool runs although sqlgate should refuse it (a write, a table outside `--allow`, a blocked function, a second statement).
- A way to write to the database, or to the file system, through the read-only layer of a backend sqlgate-mcp claims to protect (SQLite, Postgres with psycopg 3, MySQL, DuckDB).
- A tool that reveals tables or columns outside the allowlist, or credentials from the database URL.

Include the SQL or tool call, the database and version, the driver, and the sqlgate-mcp flags. If the bypass is in sqlgate's parser rather than in this server, it will be fixed in [sqlgate](https://github.com/ShashidharGJ/sqlgate) and released here too.

I aim to reply within 7 days and to release a fix with a test for the bypass.

## Supported versions

The latest release.
