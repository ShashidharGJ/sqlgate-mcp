"""Database access: read-only execution (layer 2) and schema introspection.

sqlgate (layer 1) has already checked every query before it gets here. The executor below adds a
second, independent layer so a query that slipped past the static check still cannot write:

- SQLite: the file is opened with ``mode=ro``, and an authorizer refuses everything except reads
  (this also stops ATTACH and VACUUM INTO, which ``mode=ro`` alone allows to create files).
- Postgres: ``SET TRANSACTION READ ONLY`` and ``SET LOCAL statement_timeout`` in every transaction. With
  psycopg 3 the query is sent over the extended protocol, so the server accepts exactly one statement
  (``SELECT 1; COMMIT; DELETE ...`` is an error, not three statements).
- MySQL / MariaDB: ``SET SESSION TRANSACTION READ ONLY`` (DDL commits implicitly, so the session must be
  read-only too) and ``START TRANSACTION READ ONLY``, plus ``max_execution_time`` / ``max_statement_time``.
- DuckDB: opened with ``read_only=True``, external (file and network) access disabled and the
  configuration locked.
- Everything else: the transaction is always rolled back, never committed. The database user must be
  read-only (layer 3), which is the recommendation for every backend anyway.
"""

from __future__ import annotations

import logging
import math
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import URL, Connection, Engine, make_url

from .config import StartupError, sqlglot_dialect
from .jsonsafe import to_jsonable

log = logging.getLogger("sqlgate_mcp")

READ_ONLY_MECHANISM = {
    "sqlite": "file opened with mode=ro + SQLite authorizer that allows only reads",
    "postgresql": "SET TRANSACTION READ ONLY + statement_timeout, one statement per call, always rolled back",
    "mysql": "read-only session and transaction + max_execution_time, always rolled back",
    "mariadb": "read-only session and transaction + max_statement_time, always rolled back",
    "duckdb": "read_only=True + enable_external_access=false + locked configuration",
}
ROLLBACK_ONLY = "always rolled back; the database user must be read-only"

# Schemas that hold catalogs, not user data. Never listed as tables.
SYSTEM_SCHEMAS = {
    "information_schema",
    "pg_catalog",
    "pg_toast",
    "mysql",
    "performance_schema",
    "sys",
    "crdb_internal",
    "pg_extension",
}

# --- SQLite authorizer ----------------------------------------------------------------------------
# Action codes from sqlite3.h (stable). Everything not listed here is denied, including ATTACH,
# DETACH, temp tables, CREATE/DROP/ALTER, INSERT/UPDATE/DELETE and ANALYZE.
_SQLITE_PRAGMA, _SQLITE_READ, _SQLITE_SELECT, _SQLITE_TRANSACTION = 19, 20, 21, 22
_SQLITE_FUNCTION, _SQLITE_SAVEPOINT, _SQLITE_RECURSIVE = 31, 32, 33
_SQLITE_ALLOWED = {
    _SQLITE_READ,
    _SQLITE_SELECT,
    _SQLITE_TRANSACTION,
    _SQLITE_FUNCTION,
    _SQLITE_SAVEPOINT,
    _SQLITE_RECURSIVE,
}
# Pragmas that take an argument but only read (SQLAlchemy uses these to introspect the schema).
_SQLITE_READ_PRAGMAS = {
    "table_info",
    "table_xinfo",
    "table_list",
    "foreign_key_list",
    "index_list",
    "index_info",
    "index_xinfo",
    "database_list",
    "collation_list",
    "function_list",
    "pragma_list",
}


def _sqlite_authorizer(action: int, arg1: str | None, arg2: str | None, _db: str | None, _src: str | None) -> int:
    if action in _SQLITE_ALLOWED:
        return sqlite3.SQLITE_OK
    if action == _SQLITE_PRAGMA and (arg2 is None or (arg1 or "").lower() in _SQLITE_READ_PRAGMAS):
        return sqlite3.SQLITE_OK  # reading a pragma's value; setting one is denied
    return sqlite3.SQLITE_DENY


def _sqlite_on_connect(dbapi_conn: sqlite3.Connection, _record: Any) -> None:
    dbapi_conn.execute("PRAGMA query_only = ON")
    dbapi_conn.set_authorizer(_sqlite_authorizer)


def session_setup(backend: str, timeout: float, *, mariadb: bool = False) -> list[str]:
    """Statements run at the start of every query's transaction, before the query itself."""
    ms = int(timeout * 1000)
    if backend == "postgresql":
        return ["SET TRANSACTION READ ONLY"] + ([f"SET LOCAL statement_timeout = {ms}"] if ms > 0 else [])
    if backend in ("mysql", "mariadb"):
        if ms <= 0:
            limit = []
        elif mariadb:
            limit = [f"SET SESSION max_statement_time = {timeout:g}"]
        else:
            limit = [f"SET SESSION max_execution_time = {ms}"]
        return limit + ["SET SESSION TRANSACTION READ ONLY", "START TRANSACTION READ ONLY"]
    if backend == "snowflake" and ms > 0:
        return [f"ALTER SESSION SET STATEMENT_TIMEOUT_IN_SECONDS = {max(1, math.ceil(timeout))}"]
    return []


# --- results and metadata -------------------------------------------------------------------------
class QueryFailed(Exception):
    """The database refused or aborted a query. The message is the database's own, cleaned up."""

    def __init__(self, message: str, *, timeout: bool = False):
        super().__init__(message)
        self.timeout = timeout


@dataclass
class QueryOutput:
    columns: list[str]
    rows: list[list[Any]]  # JSON-safe values
    truncated: bool
    elapsed_ms: float


@dataclass(frozen=True)
class Relation:
    """A table or view. ``schema`` is None for databases without schemas (SQLite)."""

    schema: str | None
    name: str
    kind: str = "table"  # "table" or "view"

    @property
    def qualified(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name


@dataclass
class ColumnMeta:
    name: str
    type: str
    nullable: bool
    default: str | None = None
    comment: str | None = None


@dataclass
class ForeignKeyMeta:
    columns: list[str]
    referred: Relation
    referred_columns: list[str]


@dataclass
class TableMeta:
    relation: Relation
    columns: list[ColumnMeta]
    primary_key: list[str] = field(default_factory=list)
    foreign_keys: list[ForeignKeyMeta] = field(default_factory=list)
    comment: str | None = None


# --- introspection --------------------------------------------------------------------------------
class SQLAlchemyIntrospector:
    """Schema metadata through SQLAlchemy's Inspector. Works for most backends."""

    def __init__(self, engine: Engine, *, uses_schemas: bool):
        self.engine = engine
        self.uses_schemas = uses_schemas

    def default_schema(self) -> str | None:
        return sa.inspect(self.engine).default_schema_name if self.uses_schemas else None

    def schemas(self) -> list[str | None]:
        if not self.uses_schemas:
            return [None]
        names = sa.inspect(self.engine).get_schema_names()
        return [s for s in names if s.lower() not in SYSTEM_SCHEMAS and not s.lower().startswith("pg_temp")]

    def relations(self, schema: str | None) -> list[Relation]:
        insp = sa.inspect(self.engine)
        tables = [Relation(schema, t, "table") for t in insp.get_table_names(schema=schema)]
        try:
            views = [Relation(schema, v, "view") for v in insp.get_view_names(schema=schema)]
        except NotImplementedError:
            views = []
        return tables + views

    def describe(self, rel: Relation) -> TableMeta:
        insp = sa.inspect(self.engine)
        dialect = self.engine.dialect
        columns = []
        for c in insp.get_columns(rel.name, schema=rel.schema):
            try:
                type_name = c["type"].compile(dialect=dialect)
            except Exception:  # noqa: BLE001 - some reflected types can't be compiled back
                type_name = str(c["type"])
            default = c.get("default")
            columns.append(
                ColumnMeta(
                    c["name"],
                    type_name,
                    bool(c.get("nullable", True)),
                    None if default is None else str(default),
                    c.get("comment") or None,
                )
            )
        pk = (insp.get_pk_constraint(rel.name, schema=rel.schema) or {}).get("constrained_columns") or []
        fks = []
        for fk in insp.get_foreign_keys(rel.name, schema=rel.schema):
            # No referred_schema means the table resolves through the search path: the default schema.
            ref_schema = None
            if self.uses_schemas:
                ref_schema = fk.get("referred_schema") or insp.default_schema_name or rel.schema
            fks.append(
                ForeignKeyMeta(
                    list(fk["constrained_columns"]),
                    Relation(ref_schema, fk["referred_table"]),
                    list(fk["referred_columns"]),
                )
            )
        try:
            comment = (insp.get_table_comment(rel.name, schema=rel.schema) or {}).get("text")
        except NotImplementedError:
            comment = None
        return TableMeta(rel, columns, list(pk), fks, comment or None)


class DuckDBIntrospector:
    """DuckDB's own catalog functions. duckdb_engine's Inspector support is incomplete (it borrows
    Postgres catalog queries that DuckDB can't answer), so columns and keys are read directly."""

    def __init__(self, engine: Engine):
        self.engine = engine
        self.uses_schemas = True

    def _rows(self, sql: str, **params: Any) -> list[Any]:
        with self.engine.connect() as conn:
            try:
                return list(conn.execute(sa.text(sql), params))
            finally:
                conn.rollback()

    def default_schema(self) -> str | None:
        return self._rows("SELECT current_schema()")[0][0]

    def schemas(self) -> list[str | None]:
        # DuckDB marks "main" as internal, so filter by database and name rather than the internal flag.
        rows = self._rows(
            "SELECT schema_name FROM duckdb_schemas() WHERE database_name = current_database() "
            "ORDER BY schema_name"
        )
        return [r[0] for r in rows if r[0].lower() not in SYSTEM_SCHEMAS]

    def relations(self, schema: str | None) -> list[Relation]:
        tables = self._rows(
            "SELECT table_name FROM duckdb_tables() WHERE database_name = current_database() "
            "AND schema_name = :s AND NOT internal AND NOT temporary ORDER BY 1",
            s=schema,
        )
        views = self._rows(
            "SELECT view_name FROM duckdb_views() WHERE database_name = current_database() "
            "AND schema_name = :s AND NOT internal AND NOT temporary ORDER BY 1",
            s=schema,
        )
        return [Relation(schema, r[0], "table") for r in tables] + [Relation(schema, r[0], "view") for r in views]

    def describe(self, rel: Relation) -> TableMeta:
        cols = self._rows(
            "SELECT column_name, data_type, is_nullable, column_default, comment FROM duckdb_columns() "
            "WHERE database_name = current_database() AND schema_name = :s AND table_name = :t "
            "ORDER BY column_index",
            s=rel.schema,
            t=rel.name,
        )
        cons = self._rows(
            "SELECT constraint_type, constraint_column_names, referenced_table, referenced_column_names "
            "FROM duckdb_constraints() WHERE database_name = current_database() AND schema_name = :s "
            "AND table_name = :t ORDER BY constraint_index",
            s=rel.schema,
            t=rel.name,
        )
        comment = self._rows(
            "SELECT comment FROM duckdb_tables() WHERE database_name = current_database() "
            "AND schema_name = :s AND table_name = :t",
            s=rel.schema,
            t=rel.name,
        )
        pk: list[str] = []
        fks: list[ForeignKeyMeta] = []
        for ctype, ccols, ref_table, ref_cols in cons:
            if ctype == "PRIMARY KEY":
                pk = list(ccols)
            elif ctype == "FOREIGN KEY" and ref_table:
                fks.append(ForeignKeyMeta(list(ccols), Relation(rel.schema, ref_table), list(ref_cols or [])))
        columns = [
            ColumnMeta(n, str(t), bool(nullable), None if d is None else str(d), c or None)
            for n, t, nullable, d, c in cols
        ]
        return TableMeta(rel, columns, pk, fks, (comment[0][0] if comment else None) or None)


# --- the database ---------------------------------------------------------------------------------
def _sqlite_engine(url: URL) -> Engine:
    path = url.database or ""
    if path in ("", ":memory:") or path.startswith("file:"):
        raise StartupError(
            "sqlgate-mcp needs a SQLite database file, for example sqlite:////absolute/path/to/shop.db "
            "(an in-memory database would be empty)."
        )
    file = Path(path).expanduser()
    if not file.is_file():
        raise StartupError(f"SQLite database file not found: {file.resolve()}")
    uri = f"{file.resolve().as_uri()}?mode=ro"
    engine = sa.create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(uri, uri=True, check_same_thread=False),
        poolclass=sa.pool.QueuePool,  # "sqlite://" would otherwise get the in-memory SingletonThreadPool
    )
    sa.event.listen(engine, "connect", _sqlite_on_connect)
    return engine


def _duckdb_engine(url: URL) -> Engine:
    if url.database in (None, "", ":memory:"):
        raise StartupError(
            "sqlgate-mcp needs a DuckDB database file, for example duckdb:////absolute/path/to/data.duckdb."
        )
    config = {"enable_external_access": False, "lock_configuration": True}
    return sa.create_engine(url, connect_args={"read_only": True, "config": config})


def error_message(exc: BaseException) -> str:
    """The driver's own error text on one line, without SQLAlchemy's wrapping."""
    orig = getattr(exc, "orig", None) or exc
    text = " ".join(str(orig).split()) or type(orig).__name__
    return text if len(text) <= 500 else text[:500] + "..."


_TIMEOUT_MARKERS = (
    "statement timeout",
    "interrupted",
    "interrupt error",
    "max_execution_time",
    "maximum statement execution time",
    "max_statement_time",
    "query execution was interrupted",
)


class Database:
    """A SQLAlchemy engine where every query runs read-only, with a timeout, and is rolled back."""

    def __init__(self, url: str, *, timeout: float = 15.0, dialect: str | None = None):
        try:
            self.url = make_url(url)
        except Exception as e:  # noqa: BLE001 - sqlalchemy raises ArgumentError / ValueError
            raise StartupError(f"Not a valid SQLAlchemy database URL: {e}") from None
        self.backend = self.url.get_backend_name()
        self.dialect = sqlglot_dialect(self.backend, dialect)
        self.timeout = timeout
        try:
            if self.backend == "sqlite":
                self.engine = _sqlite_engine(self.url)
            elif self.backend == "duckdb":
                self.engine = _duckdb_engine(self.url)
            else:
                self.engine = sa.create_engine(self.url, pool_pre_ping=True)
        except StartupError:
            raise
        except Exception as e:  # noqa: BLE001 - missing driver, bad options, ...
            raise StartupError(
                f"Could not create a database engine for {self.safe_url}: {error_message(e)}"
            ) from None
        if self.backend == "duckdb":
            self.introspector: SQLAlchemyIntrospector | DuckDBIntrospector = DuckDBIntrospector(self.engine)
        else:
            self.introspector = SQLAlchemyIntrospector(self.engine, uses_schemas=self.backend != "sqlite")
        self.read_only_mechanism = READ_ONLY_MECHANISM.get(self.backend, ROLLBACK_ONLY)

    @property
    def safe_url(self) -> str:
        return self.url.render_as_string(hide_password=True)

    def ping(self) -> None:
        try:
            with self.engine.connect() as conn:
                conn.rollback()
        except Exception as e:  # noqa: BLE001 - surface any driver error at startup
            raise StartupError(f"Could not connect to {self.safe_url}: {error_message(e)}") from None

    def _setup_statements(self) -> list[str]:
        return session_setup(
            self.backend, self.timeout, mariadb=bool(getattr(self.engine.dialect, "is_mariadb", False))
        )

    @contextmanager
    def _deadline(self, conn: Connection) -> Iterator[None]:
        """Client-side timeout for backends without a server-side statement timeout."""
        dbapi = conn.connection.dbapi_connection
        if self.timeout <= 0 or dbapi is None:
            yield
        elif self.backend == "sqlite":
            deadline = time.monotonic() + self.timeout
            dbapi.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            try:
                yield
            finally:
                dbapi.set_progress_handler(None, 0)
        elif self.backend == "duckdb" and hasattr(dbapi, "interrupt"):
            timer = threading.Timer(self.timeout, dbapi.interrupt)
            timer.daemon = True
            timer.start()
            try:
                yield
            finally:
                timer.cancel()
        else:
            yield

    def _fetch(self, conn: Connection, sql: str, n: int) -> tuple[list[str], list[Any]]:
        if self.backend == "postgresql" and self.engine.dialect.driver == "psycopg":
            # prepare=True makes psycopg use the extended query protocol, where the server parses exactly
            # one statement. Without it (and always with psycopg2) "SELECT 1; COMMIT; DELETE ..." would run
            # as three statements, and COMMIT would end the read-only transaction.
            cur = conn.connection.dbapi_connection.cursor()
            try:
                cur.execute(sql, prepare=True)
                if cur.description is None:
                    return [], []
                return [d.name for d in cur.description], list(cur.fetchmany(n))
            finally:
                cur.close()
        result = conn.exec_driver_sql(sql, execution_options={"no_parameters": True})
        try:
            return (list(result.keys()), list(result.fetchmany(n))) if result.returns_rows else ([], [])
        finally:
            result.close()

    def warnings(self) -> list[str]:
        """Setup advice to log at startup."""
        out = []
        if self.backend == "postgresql" and self.engine.dialect.driver != "psycopg":
            out.append(
                f"the {self.engine.dialect.driver} driver can send several statements in one call; use "
                "postgresql+psycopg:// (psycopg 3) so the server accepts one statement per query"
            )
        if self.backend not in READ_ONLY_MECHANISM:
            out.append(
                f"{self.backend}: sqlgate-mcp can only roll back, not enforce read-only; connect as a "
                "read-only database user"
            )
        return out

    def execute(self, sql: str, max_rows: int) -> QueryOutput:
        """Run one query read-only and return at most ``max_rows`` rows. Never commits.

        It does NOT check the SQL; callers must run it through sqlgate first. It is public so the
        read-only layer can be tested on its own.
        """
        start = time.perf_counter()
        try:
            with self.engine.connect() as conn:
                try:
                    for stmt in self._setup_statements():
                        conn.exec_driver_sql(stmt)
                    with self._deadline(conn):
                        columns, raw = self._fetch(conn, sql, max_rows + 1)
                finally:
                    conn.rollback()
        except Exception as e:  # noqa: BLE001 - every driver has its own exception types
            elapsed = time.perf_counter() - start
            msg = error_message(e)
            low = msg.lower()
            timed_out = self.timeout > 0 and (any(m in low for m in _TIMEOUT_MARKERS) or elapsed >= self.timeout)
            raise QueryFailed(msg, timeout=timed_out) from e
        rows = [[to_jsonable(v) for v in row] for row in raw[:max_rows]]
        return QueryOutput(columns, rows, len(raw) > max_rows, round((time.perf_counter() - start) * 1000, 1))
