# Contributing to sqlgate-mcp

Thanks for helping. The most useful contributions are:

- **A query that gets through when it shouldn't.** If it's a write, a disallowed table or anything else that weakens the guarantees, report it privately (see [SECURITY.md](SECURITY.md)), not in a public issue.
- **A safe query that's refused** (false positive). Open an issue with the SQL, the database and the flags you used. If the refusal comes from sqlgate itself, it may belong in [sqlgate](https://github.com/ShashidharGJ/sqlgate/issues).
- **Backend support.** Testing sqlgate-mcp against MySQL, SQL Server, Snowflake or BigQuery, and adding a read-only mechanism or a CI job for one of them. See the roadmap in the README.

## Setup

sqlgate is not on PyPI yet, so clone it next to this repository; `pyproject.toml` points at `../sqlgate`:

```bash
git clone https://github.com/ShashidharGJ/sqlgate
git clone https://github.com/ShashidharGJ/sqlgate-mcp
cd sqlgate-mcp
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

The Postgres tests are skipped unless you point them at a scratch database (they create and drop their own schema):

```bash
SQLGATE_MCP_TEST_POSTGRES_URL=postgresql+psycopg://postgres:postgres@localhost:5432/postgres uv run pytest -m postgres
```

To try your changes end to end:

```bash
python examples/make_demo_db.py
uv run python examples/smoke_test.py demo.db
```

## Where things live

| File | What it does |
|---|---|
| `src/sqlgate_mcp/service.py` | The tools as plain Python: guard, limit, run, error messages |
| `src/sqlgate_mcp/db.py` | Engines, read-only execution per backend, schema introspection |
| `src/sqlgate_mcp/server.py` | MCP wiring: tool and resource registration, descriptions |
| `src/sqlgate_mcp/cli.py` | Command-line flags and `SQLGATE_MCP_URL` |
| `src/sqlgate_mcp/jsonsafe.py` | Database values to JSON |

## Guidelines

- Every change to what is blocked or allowed needs a test: one case that is refused and, where it makes sense, a similar one that works.
- Changes to the read-only layer need a test that calls `Database.execute()` directly, with the guard skipped, and checks the data is unchanged.
- Tool descriptions and error messages are read by the model. Keep them short, say what comes back and what the limits are, and tell the model how to fix a refused query.
- Run `uv run ruff check . && uv run ruff format .` before you push.

## Releasing (maintainers)

1. sqlgate must be on PyPI first, since sqlgate-mcp depends on it.
2. Bump `version` in `pyproject.toml` and `__version__` in `src/sqlgate_mcp/__init__.py`, and update `CHANGELOG.md`.
3. Tag and push: `git tag v0.x.y && git push --tags`. The `publish` workflow tests, builds and uploads to PyPI through trusted publishing.
