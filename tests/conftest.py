import sqlite3
from pathlib import Path

import pytest

from sqlgate_mcp.config import Settings
from sqlgate_mcp.service import SqlGateService

ALLOWED = ("customers", "orders", "products", "customer_totals")

SCHEMA = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT,
    country TEXT
);
CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    price NUMERIC NOT NULL,
    thumbnail BLOB
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL DEFAULT 1,
    ordered_at TEXT
);
-- outside the allowlist
CREATE TABLE secrets (id INTEGER PRIMARY KEY, api_key TEXT);
CREATE VIEW customer_totals AS
    SELECT c.id AS customer_id, c.name, COUNT(o.id) AS order_count
    FROM customers c LEFT JOIN orders o ON o.customer_id = c.id GROUP BY c.id, c.name;
"""

N_CUSTOMERS = 25


def build_db(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO customers VALUES (?, ?, ?, ?)",
        [(i, f"Customer {i}", f"c{i}@example.com", ["IN", "US", "DE"][i % 3]) for i in range(1, N_CUSTOMERS + 1)],
    )
    conn.executemany(
        "INSERT INTO products VALUES (?, ?, ?, ?)",
        [(1, "Kettle", 24.5, b"\x89PNG"), (2, "Mug", 8, None), (3, "Teapot", 31.25, None)],
    )
    conn.executemany(
        "INSERT INTO orders VALUES (?, ?, ?, ?, ?)",
        [(i, (i % N_CUSTOMERS) + 1, (i % 3) + 1, (i % 4) + 1, f"2026-0{(i % 9) + 1}-15") for i in range(1, 41)],
    )
    conn.execute("INSERT INTO secrets VALUES (1, 'sk-do-not-leak')")
    conn.commit()
    conn.close()
    return path


def count(path: Path, table: str) -> int:
    with sqlite3.connect(path) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return build_db(tmp_path / "shop.db")


@pytest.fixture
def make_service(db_path: Path):
    def make(**overrides) -> SqlGateService:
        options = {"url": f"sqlite:///{db_path}", "allow": ALLOWED, **overrides}
        return SqlGateService.from_settings(Settings(**options))

    return make


@pytest.fixture
def service(make_service) -> SqlGateService:
    return make_service()
