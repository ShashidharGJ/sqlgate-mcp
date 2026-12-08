"""Layer 1: queries sqlgate refuses, the messages the model gets back, and the row limit."""

import pytest
from conftest import N_CUSTOMERS, count

from sqlgate_mcp.service import ToolCallError

BLOCKED = [
    ("DROP TABLE customers", "read_only"),
    ("DELETE FROM orders", "read_only"),
    ("INSERT INTO customers (id, name) VALUES (99, 'x')", "read_only"),
    ("UPDATE products SET price = 0", "read_only"),
    ("REPLACE INTO customers (id, name) VALUES (1, 'x')", "read_only"),
    ("CREATE TABLE t AS SELECT * FROM customers", "read_only"),
    ("ATTACH DATABASE '/tmp/evil.db' AS evil", "read_only"),
    ("PRAGMA query_only = 0", "read_only"),
    ("PRAGMA writable_schema = 1", "read_only"),
    ("VACUUM INTO '/tmp/copy.db'", "read_only"),
    ("SELECT id FROM customers; DROP TABLE customers", "statements"),
    ("SELECT api_key FROM secrets", "table"),
    ("SELECT c.name FROM customers c JOIN secrets s ON s.id = c.id", "table"),
    ("SELECT name, sql FROM sqlite_master", "system"),
    ("SELECT load_extension('evil.so')", "function"),
    ("SELEC name FRM customers", "parse"),
]


@pytest.mark.parametrize(("sql", "rule"), BLOCKED)
def test_blocked_queries_name_the_rule_and_the_fix(service, db_path, sql, rule):
    with pytest.raises(ToolCallError) as e:
        service.run_query(sql)
    err = e.value
    assert err.kind == "blocked" and err.rule == rule
    msg = str(err)
    assert msg.startswith(f"Query blocked by sqlgate (rule: {rule}): ")
    assert "\nHow to fix: " in msg
    assert count(db_path, "customers") == N_CUSTOMERS
    assert count(db_path, "secrets") == 1


def test_select_star_blocked_only_when_denied(make_service):
    assert make_service().run_query("SELECT * FROM products").row_count == 3
    with pytest.raises(ToolCallError) as e:
        make_service(deny_select_star=True).run_query("SELECT * FROM products")
    assert e.value.rule == "star"
    assert "describe_table" in str(e.value)


def test_table_hint_points_at_list_tables(service):
    with pytest.raises(ToolCallError, match="How to fix: Query only tables returned by list_tables"):
        service.run_query("SELECT api_key FROM secrets")


def test_ctes_and_subqueries_are_fine(service):
    sql = """
        WITH big AS (SELECT customer_id, SUM(quantity) AS q FROM orders GROUP BY customer_id)
        SELECT c.name, big.q FROM customers c JOIN big ON big.customer_id = c.id
        WHERE big.q >= (SELECT MAX(q) FROM big)
    """
    assert service.run_query(sql).row_count >= 1


# ---- row limit -------------------------------------------------------------------------------
@pytest.fixture
def small(make_service):
    return make_service(max_rows=10)


def test_limit_added_and_truncated_flag(small):
    result = small.run_query("SELECT id FROM customers ORDER BY id")
    assert result.row_count == 10 and result.truncated is True
    assert result.rows[-1] == [10]
    assert "Only the first 10 rows" in result.note


def test_bigger_limit_is_lowered(small):
    result = small.run_query("SELECT id FROM customers LIMIT 1000")
    assert result.row_count == 10 and result.truncated is True


def test_smaller_limit_is_kept(small):
    result = small.run_query("SELECT id FROM customers LIMIT 3")
    assert result.row_count == 3 and result.truncated is False and result.note is None


def test_exactly_max_rows_is_not_truncated(small):
    result = small.run_query("SELECT id FROM customers LIMIT 10")
    assert result.row_count == 10 and result.truncated is False


def test_aggregate_is_not_truncated(small):
    result = small.run_query("SELECT COUNT(*) FROM customers")
    assert result.rows == [[N_CUSTOMERS]] and result.truncated is False
