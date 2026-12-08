"""DuckDB backend. Skipped when duckdb / duckdb_engine are not installed."""

import pytest

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("duckdb_engine")

from sqlgate_mcp.config import Settings  # noqa: E402
from sqlgate_mcp.db import QueryFailed  # noqa: E402
from sqlgate_mcp.service import SqlGateService, ToolCallError  # noqa: E402


@pytest.fixture
def duck_path(tmp_path):
    path = tmp_path / "shop.duckdb"
    conn = duckdb.connect(str(path))
    conn.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, signed_up DATE)")
    conn.execute(
        "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(id), "
        "total DECIMAL(10, 2) NOT NULL)"
    )
    conn.execute("CREATE TABLE secrets (api_key VARCHAR)")
    conn.execute("CREATE VIEW big_orders AS SELECT id, total FROM orders WHERE total > 20")
    conn.execute("COMMENT ON TABLE customers IS 'One row per customer'")
    conn.execute("INSERT INTO customers VALUES (1, 'Ann', DATE '2026-01-05'), (2, 'Bob', NULL)")
    conn.execute("INSERT INTO orders VALUES (1, 1, 12.50), (2, 1, 30.00), (3, 2, 99.99)")
    conn.execute("INSERT INTO secrets VALUES ('sk-do-not-leak')")
    conn.close()
    return path


@pytest.fixture
def duck(duck_path):
    settings = Settings(url=f"duckdb:///{duck_path}", allow=("customers", "orders", "big_orders"), max_rows=2)
    svc = SqlGateService.from_settings(settings)
    yield svc
    svc.db.engine.dispose()


def test_duckdb_tools(duck):
    assert duck.db.dialect == "duckdb"
    assert duck.allow == ("main.customers", "main.orders", "main.big_orders")
    tables = duck.list_tables()
    assert tables.tables == ["main.customers", "main.orders"] and tables.views == ["main.big_orders"]

    info = duck.describe_table("orders")
    assert info.table == "main.orders" and info.primary_key == ["id"]
    assert [(c.name, c.type, c.nullable) for c in info.columns] == [
        ("id", "INTEGER", False),
        ("customer_id", "INTEGER", True),
        ("total", "DECIMAL(10,2)", False),
    ]
    assert [(fk.columns, fk.references, fk.referenced_columns) for fk in info.foreign_keys] == [
        (["customer_id"], "main.customers", ["id"]),
    ]
    assert duck.describe_table("main.customers").comment == "One row per customer"
    assert duck.describe_table("big_orders").kind == "view"

    result = duck.run_query(
        "SELECT c.name, SUM(o.total) AS spent FROM customers c JOIN orders o "
        "ON o.customer_id = c.id GROUP BY c.name ORDER BY c.name"
    )
    assert result.rows == [["Ann", 42.5], ["Bob", 99.99]]
    assert duck.run_query("SELECT signed_up FROM customers WHERE id = 1").rows == [["2026-01-05"]]

    truncated = duck.run_query("SELECT id FROM orders ORDER BY id")
    assert truncated.rows == [[1], [2]] and truncated.truncated is True
    assert duck.sample_rows("customers", n=1).row_count == 1
    assert "## main.orders" in duck.schema_overview()


@pytest.mark.parametrize(
    ("sql", "rule"),
    [
        ("SELECT api_key FROM secrets", "table"),
        ("SELECT * FROM read_csv('/etc/hosts')", "function"),
        ("COPY customers TO '/tmp/out.csv'", "read_only"),
        ("INSERT INTO customers VALUES (3, 'x', NULL)", "read_only"),
    ],
)
def test_duckdb_guard(duck, sql, rule):
    with pytest.raises(ToolCallError) as e:
        duck.run_query(sql)
    assert e.value.rule == rule


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO customers VALUES (3, 'intruder', NULL)",
        "UPDATE orders SET total = 0",
        "DROP TABLE secrets",
        "SELECT 1; DELETE FROM orders",
        "SELECT * FROM read_csv('/etc/hosts')",
        "SET enable_external_access = true",
    ],
)
def test_duckdb_read_only_without_the_guard(duck, duck_path, tmp_path, sql):
    with pytest.raises(QueryFailed):
        duck.db.execute(sql, max_rows=10)
    for attempt in (f"ATTACH '{tmp_path / 'new.duckdb'}' AS evil", f"COPY orders TO '{tmp_path / 'out.csv'}'"):
        with pytest.raises(QueryFailed):
            duck.db.execute(attempt, max_rows=10)
    assert not (tmp_path / "new.duckdb").exists() and not (tmp_path / "out.csv").exists()
    duck.db.engine.dispose()
    conn = duckdb.connect(str(duck_path), read_only=True)
    assert conn.execute("SELECT COUNT(*), SUM(total)::DOUBLE FROM orders").fetchone() == (3, 142.49)
    conn.close()


def test_duckdb_timeout(duck_path):
    svc = SqlGateService.from_settings(Settings(url=f"duckdb:///{duck_path}", allow=("customers",), timeout=0.3))
    with pytest.raises(ToolCallError) as e:
        svc.run_query("SELECT SUM(a.range * b.range) FROM range(100000) AS a, range(100000) AS b")
    assert e.value.kind == "timeout"
    svc.db.engine.dispose()
