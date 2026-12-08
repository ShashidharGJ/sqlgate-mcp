"""Layer 2: the database connection itself is read-only, even if sqlgate were bypassed.

These tests call Database.execute() directly, which skips the sqlgate check on purpose.
"""

import hashlib

import pytest
from conftest import N_CUSTOMERS, count

from sqlgate_mcp.db import QueryFailed, session_setup


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


WRITES = [
    "INSERT INTO customers (id, name) VALUES (999, 'intruder')",
    "UPDATE customers SET name = 'x'",
    "DELETE FROM customers",
    "DROP TABLE customers",
    "CREATE TABLE stolen AS SELECT * FROM secrets",
    "CREATE TEMP TABLE scratch (x)",
    "ALTER TABLE customers ADD COLUMN pwned TEXT",
    "PRAGMA query_only = 0",
    "PRAGMA writable_schema = 1",
    "PRAGMA user_version = 7",
    "ANALYZE",
]


@pytest.mark.parametrize("sql", WRITES)
def test_sqlite_writes_fail_without_the_guard(service, db_path, sql):
    before = digest(db_path)
    with pytest.raises(QueryFailed):
        service.db.execute(sql, max_rows=10)
    assert digest(db_path) == before
    assert count(db_path, "customers") == N_CUSTOMERS


def test_sqlite_attach_and_vacuum_into_cannot_create_files(service, tmp_path):
    # mode=ro alone allows both of these to create files; the authorizer stops them.
    for sql in (f"ATTACH DATABASE '{tmp_path / 'new.db'}' AS evil", f"VACUUM INTO '{tmp_path / 'copy.db'}'"):
        with pytest.raises(QueryFailed):
            service.db.execute(sql, max_rows=10)
    assert not (tmp_path / "new.db").exists()
    assert not (tmp_path / "copy.db").exists()


def test_sqlite_reads_and_introspection_still_work(service):
    out = service.db.execute("SELECT COUNT(*) FROM customers", max_rows=10)
    assert out.rows == [[N_CUSTOMERS]]
    # SQLAlchemy reads pragmas to introspect; the authorizer must allow those.
    assert service.describe_table("orders").primary_key == ["id"]


def test_executor_caps_rows_even_without_a_limit(service):
    out = service.db.execute("SELECT id FROM customers", max_rows=4)
    assert len(out.rows) == 4 and out.truncated is True


def test_session_setup_statements_per_backend():
    assert session_setup("postgresql", 15) == ["SET TRANSACTION READ ONLY", "SET LOCAL statement_timeout = 15000"]
    assert session_setup("postgresql", 0) == ["SET TRANSACTION READ ONLY"]
    read_only = ["SET SESSION TRANSACTION READ ONLY", "START TRANSACTION READ ONLY"]
    assert session_setup("mysql", 2.5) == ["SET SESSION max_execution_time = 2500", *read_only]
    assert session_setup("mysql", 2.5, mariadb=True) == ["SET SESSION max_statement_time = 2.5", *read_only]
    assert session_setup("mysql", 0) == read_only
    assert session_setup("snowflake", 1.2) == ["ALTER SESSION SET STATEMENT_TIMEOUT_IN_SECONDS = 2"]
    assert session_setup("sqlite", 15) == []
    assert session_setup("mssql", 15) == []
