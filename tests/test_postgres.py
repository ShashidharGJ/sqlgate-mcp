"""Postgres backend, against a live server. Skipped unless SQLGATE_MCP_TEST_POSTGRES_URL is set.

CI runs this against a postgres:16 service container. Locally, for example:
    SQLGATE_MCP_TEST_POSTGRES_URL=postgresql+psycopg://postgres:postgres@localhost:5432/postgres uv run pytest -m postgres
The tests create and drop their own schema, so point them at a scratch database.
"""

import os
import uuid

import pytest

URL = os.environ.get("SQLGATE_MCP_TEST_POSTGRES_URL")
pytestmark = [pytest.mark.postgres, pytest.mark.skipif(not URL, reason="SQLGATE_MCP_TEST_POSTGRES_URL not set")]

if URL:
    import sqlalchemy as sa

    from sqlgate_mcp.config import Settings
    from sqlgate_mcp.db import QueryFailed
    from sqlgate_mcp.service import SqlGateService, ToolCallError


@pytest.fixture(scope="module")
def schema():
    name = f"sqlgate_test_{uuid.uuid4().hex[:8]}"
    admin = sa.create_engine(URL)
    with admin.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {name}")
        conn.exec_driver_sql(
            f"CREATE TABLE {name}.customers (id INT PRIMARY KEY, name TEXT NOT NULL, "
            "signed_up DATE, ref UUID, meta JSONB)"
        )
        conn.exec_driver_sql(
            f"CREATE TABLE {name}.orders (id INT PRIMARY KEY, "
            f"customer_id INT NOT NULL REFERENCES {name}.customers(id), total NUMERIC(10,2))"
        )
        conn.exec_driver_sql(f"CREATE TABLE {name}.secrets (api_key TEXT)")
        conn.exec_driver_sql(f"COMMENT ON TABLE {name}.customers IS 'One row per customer'")
        conn.exec_driver_sql(
            f"INSERT INTO {name}.customers VALUES (1, 'Ann', '2026-01-05', "
            "'12345678-1234-5678-1234-567812345678', '{\"tier\": \"gold\"}'), (2, 'Bob', NULL, NULL, NULL)"
        )
        conn.exec_driver_sql(f"INSERT INTO {name}.orders VALUES (1, 1, 12.50), (2, 1, 30.00), (3, 2, 99.99)")
        conn.exec_driver_sql(f"INSERT INTO {name}.secrets VALUES ('sk-do-not-leak')")
    yield name
    with admin.begin() as conn:
        conn.exec_driver_sql(f"DROP SCHEMA {name} CASCADE")
    admin.dispose()


@pytest.fixture
def pg(schema):
    svc = SqlGateService.from_settings(
        Settings(url=URL, allow=(f"{schema}.customers", f"{schema}.orders"), max_rows=2, timeout=1)
    )
    yield svc
    svc.db.engine.dispose()


def orders_total(schema):
    engine = sa.create_engine(URL)
    with engine.connect() as conn:
        total = conn.exec_driver_sql(f"SELECT COUNT(*), SUM(total)::float8 FROM {schema}.orders").one()
    engine.dispose()
    return tuple(total)


def test_postgres_tools(pg, schema):
    assert pg.db.dialect == "postgres" and pg.default_schema == "public"
    assert pg.list_tables().tables == [f"{schema}.customers", f"{schema}.orders"]
    info = pg.describe_table(f"{schema}.orders")
    assert info.primary_key == ["id"]
    assert [(fk.columns, fk.references) for fk in info.foreign_keys] == [(["customer_id"], f"{schema}.customers")]
    assert pg.describe_table(f"{schema}.customers").comment == "One row per customer"

    row = pg.run_query(f"SELECT name, signed_up, ref, meta FROM {schema}.customers WHERE id = 1").rows[0]
    assert row == ["Ann", "2026-01-05", "12345678-1234-5678-1234-567812345678", {"tier": "gold"}]
    spent = pg.run_query(f"SELECT SUM(total) FROM {schema}.orders WHERE customer_id = 1").rows
    assert spent == [[42.5]]
    truncated = pg.run_query(f"SELECT id FROM {schema}.orders ORDER BY id")
    assert truncated.rows == [[1], [2]] and truncated.truncated is True
    assert pg.sample_rows(f"{schema}.customers", n=1).row_count == 1


def test_postgres_guard(pg, schema):
    with pytest.raises(ToolCallError) as e:
        pg.run_query(f"SELECT api_key FROM {schema}.secrets")
    assert e.value.rule == "table"
    with pytest.raises(ToolCallError) as e:
        pg.run_query("SELECT pg_sleep(5)")
    assert e.value.rule == "function"


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO {s}.orders VALUES (9, 1, 1)",
        "UPDATE {s}.orders SET total = 0",
        "DELETE FROM {s}.orders",
        "DROP TABLE {s}.secrets",
        "WITH d AS (DELETE FROM {s}.orders RETURNING id) SELECT id FROM d",
        # Stacked statements: psycopg 3's extended protocol makes the server refuse more than one.
        "SELECT 1; DELETE FROM {s}.orders",
        "COMMIT; DELETE FROM {s}.orders",
        "SET TRANSACTION READ WRITE; DELETE FROM {s}.orders",
    ],
)
def test_postgres_read_only_without_the_guard(pg, schema, sql):
    with pytest.raises(QueryFailed):
        pg.db.execute(sql.format(s=schema), max_rows=10)
    assert orders_total(schema) == (3, pytest.approx(142.49))


def test_postgres_statement_timeout(pg):
    with pytest.raises(QueryFailed) as e:
        pg.db.execute("SELECT pg_sleep(5)", max_rows=1)  # bypasses the guard, which would block pg_sleep
    assert e.value.timeout is True
