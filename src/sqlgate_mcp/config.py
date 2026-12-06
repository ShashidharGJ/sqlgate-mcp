"""Settings, errors and the SQLAlchemy -> sqlglot dialect mapping."""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable
from dataclasses import dataclass

import sqlglot

# SQLAlchemy backend name (the part of the URL before "+driver") -> sqlglot dialect.
SQLGLOT_DIALECTS: dict[str, str] = {
    "postgresql": "postgres",
    "cockroachdb": "postgres",
    "redshift": "redshift",
    "mysql": "mysql",
    "mariadb": "mysql",
    "mssql": "tsql",
    "sqlite": "sqlite",
    "duckdb": "duckdb",
    "snowflake": "snowflake",
    "bigquery": "bigquery",
    "oracle": "oracle",
    "trino": "trino",
    "presto": "presto",
    "databricks": "databricks",
    "clickhouse": "clickhouse",
    "clickhousedb": "clickhouse",
    "awsathena": "athena",
    "hive": "hive",
    "teradatasql": "teradata",
}

DEFAULT_MAX_ROWS = 200
DEFAULT_TIMEOUT = 15.0


class StartupError(Exception):
    """Bad configuration or an unreachable database, reported before the server starts."""


@dataclass(frozen=True)
class Settings:
    url: str
    allow: tuple[str, ...] = ()
    max_rows: int = DEFAULT_MAX_ROWS
    timeout: float = DEFAULT_TIMEOUT
    deny_select_star: bool = False
    audit_log: str | None = None
    dialect: str | None = None  # sqlglot dialect override; None = derive from the URL


def sqlglot_dialect(backend: str, override: str | None = None) -> str:
    """Pick the sqlglot dialect for a SQLAlchemy backend name such as "postgresql" or "mssql"."""
    name = override or SQLGLOT_DIALECTS.get(backend.lower())
    if name is None:
        known = ", ".join(sorted(SQLGLOT_DIALECTS))
        raise StartupError(
            f"Don't know which SQL dialect '{backend}' speaks. Pass --dialect with a sqlglot dialect name "
            f"(for example --dialect postgres). Known backends: {known}."
        )
    try:
        sqlglot.Dialect.get_or_raise(name)
    except ValueError as e:
        raise StartupError(f"Unknown sqlglot dialect '{name}': {e}") from e
    return name


def split_allow(values: Iterable[str]) -> tuple[str, ...]:
    """Flatten repeated and comma-separated --allow values."""
    return tuple(part.strip() for v in values for part in v.split(",") if part.strip())


def normalize_allow(entries: Iterable[str], default_schema: str | None, schemas: Iterable[str]) -> tuple[str, ...]:
    """Make bare table names in the allowlist match the way sqlgate names tables.

    sqlgate qualifies unqualified table references with the default schema (``orders`` becomes
    ``public.orders`` on Postgres), so a bare ``--allow orders`` would never match. A bare entry that
    names an existing schema (or a glob that matches one) stays a schema entry; any other bare entry
    is treated as a table in the default schema. Databases without schemas (SQLite) are left alone.
    """
    entries = [e.strip() for e in entries if e.strip()]
    if not default_schema:
        return tuple(entries)
    known = {s.lower() for s in schemas}
    out = []
    for e in entries:
        low = e.lower()
        is_glob = any(c in low for c in "*?[")
        if "." in low or low in known or (is_glob and any(fnmatch.fnmatchcase(s, low) for s in known)):
            out.append(e)
        else:
            out.append(f"{default_schema}.{e}")
    return tuple(out)
