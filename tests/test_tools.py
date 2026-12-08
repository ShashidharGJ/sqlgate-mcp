"""Each tool, called directly on the service (no MCP transport)."""

import pytest
from conftest import N_CUSTOMERS

from sqlgate_mcp.service import ToolCallError


def test_list_tables_respects_allowlist(service):
    result = service.list_tables()
    assert result.tables == ["customers", "orders", "products"]
    assert result.views == ["customer_totals"]


def test_list_tables_without_allowlist_shows_everything_but_system_tables(make_service):
    result = make_service(allow=()).list_tables()
    assert result.tables == ["customers", "orders", "products", "secrets"]
    assert "sqlite_master" not in result.tables


def test_list_tables_with_glob(make_service):
    assert make_service(allow=("c*",)).list_tables().tables == ["customers"]


def test_describe_table_columns_and_keys(service):
    info = service.describe_table("orders")
    assert info.table == "orders" and info.kind == "table"
    cols = {c.name: c for c in info.columns}
    assert list(cols) == ["id", "customer_id", "product_id", "quantity", "ordered_at"]
    assert cols["customer_id"].type == "INTEGER" and cols["customer_id"].nullable is False
    assert cols["ordered_at"].nullable is True
    assert cols["quantity"].default == "1"
    assert info.primary_key == ["id"]
    refs = {fk.references: (fk.columns, fk.referenced_columns) for fk in info.foreign_keys}
    assert refs == {"customers": (["customer_id"], ["id"]), "products": (["product_id"], ["id"])}


def test_describe_view(service):
    info = service.describe_table("customer_totals")
    assert info.kind == "view"
    assert [c.name for c in info.columns] == ["customer_id", "name", "order_count"]


def test_describe_table_accepts_quotes_and_case(service):
    assert service.describe_table('"Customers"').table == "customers"
    assert service.describe_table(" `products` ").table == "products"


def test_describe_table_hides_foreign_keys_to_tables_you_cannot_query(make_service):
    info = make_service(allow=("orders",)).describe_table("orders")
    assert info.foreign_keys == []


def test_describe_table_refuses_tables_outside_allowlist(service):
    with pytest.raises(ToolCallError) as e:
        service.describe_table("secrets")
    assert e.value.kind == "not_found"
    assert "isn't allowed" in str(e.value) and "list_tables" in str(e.value)


def test_describe_table_suggests_close_names(service):
    with pytest.raises(ToolCallError, match="Did you mean: orders"):
        service.describe_table("ordrs")


def test_sample_rows_default_and_cap(service):
    assert service.sample_rows("customers").row_count == 5
    capped = service.sample_rows("customers", n=500)
    assert capped.row_count == 20 and capped.note == "n was capped at 20."
    assert service.sample_rows("customers", n=0).row_count == 1


def test_sample_rows_respects_max_rows(make_service):
    assert make_service(max_rows=3).sample_rows("customers", n=10).row_count == 3


def test_sample_rows_uses_explicit_columns_so_it_works_with_select_star_denied(make_service):
    result = make_service(deny_select_star=True).sample_rows("products", n=2)
    assert result.columns == ["id", "name", "price", "thumbnail"]
    assert result.rows[0] == [1, "Kettle", 24.5, "0x89504e47"]


def test_sample_rows_refuses_tables_outside_allowlist(service):
    with pytest.raises(ToolCallError):
        service.sample_rows("secrets")


def test_check_sql_ok(service):
    result = service.check_sql("SELECT c.name FROM customers c JOIN orders o ON o.customer_id = c.id")
    assert result.ok and result.tables == ["customers", "orders"]
    assert result.rule is None and result.hint is None


def test_check_sql_blocked_has_rule_reason_and_hint(service):
    result = service.check_sql("SELECT api_key FROM secrets")
    assert not result.ok and result.rule == "table"
    assert "secrets" in result.reason
    assert "list_tables" in result.hint


def test_check_sql_does_not_run_anything(service, db_path):
    from conftest import count

    assert not service.check_sql("DELETE FROM customers").ok
    assert count(db_path, "customers") == N_CUSTOMERS


def test_run_query(service):
    result = service.run_query("SELECT country, COUNT(*) AS n FROM customers GROUP BY country ORDER BY country")
    assert result.columns == ["country", "n"]
    assert result.rows == [["DE", 8], ["IN", 8], ["US", 9]]
    assert result.row_count == 3 and result.truncated is False
    assert result.elapsed_ms >= 0 and result.note is None


def test_run_query_values_list(service):
    # sqlgate's enforce_limit() can't wrap a bare VALUES list; the server still runs it, capped by the fetch.
    assert service.run_query("VALUES (1), (2)").rows == [[1], [2]]


def test_run_query_database_error_is_readable(service):
    with pytest.raises(ToolCallError) as e:
        service.run_query("SELECT no_such_column FROM customers")
    assert e.value.kind == "database"
    msg = str(e.value)
    assert "no such column: no_such_column" in msg and "describe_table" in msg
    assert "Traceback" not in msg


def test_run_query_timeout(make_service):
    slow = make_service(timeout=0.2)
    with pytest.raises(ToolCallError) as e:
        slow.run_query("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT MAX(x) FROM n")
    assert e.value.kind == "timeout"
    assert "timed out after 0.2s" in str(e.value)


def test_schema_overview(service):
    text = service.schema_overview()
    assert text.startswith("# Database schema (sqlite)")
    assert "## orders" in text and "## customer_totals (view)" in text
    assert "- customer_id INTEGER (not null, references customers.id)" in text
    assert "- id INTEGER (primary key)" in text
    assert "secrets" not in text


def test_instructions_mention_limits(make_service):
    text = make_service(max_rows=50, deny_select_star=True).instructions()
    assert "at most 50 rows" in text and "SELECT * is not allowed" in text


def test_awkward_identifiers_are_quoted(tmp_path):
    import sqlite3

    from sqlgate_mcp.config import Settings
    from sqlgate_mcp.service import SqlGateService

    path = tmp_path / "odd.db"
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE "Order Notes" ("from" TEXT, "Mixed Case" INTEGER, plain TEXT)')
        conn.execute("INSERT INTO \"Order Notes\" VALUES ('a', 1, 'x'), ('b', 2, 'y')")
    svc = SqlGateService.from_settings(Settings(url=f"sqlite:///{path}", allow=("order notes",)))
    assert svc.list_tables().tables == ["Order Notes"]
    assert [c.name for c in svc.describe_table("Order Notes").columns] == ["from", "Mixed Case", "plain"]
    result = svc.sample_rows('"Order Notes"', n=1)
    assert result.columns == ["from", "Mixed Case", "plain"] and result.rows == [["a", 1, "x"]]
    assert result.truncated is False
