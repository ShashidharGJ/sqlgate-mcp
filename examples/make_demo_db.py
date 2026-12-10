"""Build a small, deterministic shop database to try sqlgate-mcp with. Standard library only.

    python examples/make_demo_db.py            # writes ./demo.db
    python examples/make_demo_db.py /tmp/x.db  # or anywhere else

Tables: customers, products, orders, order_items, plus employees (salaries), which the quickstart
leaves out of the allowlist so you can watch the guard refuse it. The same seed always produces the
same data, so example questions have stable answers.
"""

from __future__ import annotations

import random
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

SEED = 42
START = date(2025, 1, 1)

SCHEMA = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    country TEXT NOT NULL,
    signup_date DATE NOT NULL
);
CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price NUMERIC(10, 2) NOT NULL
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_date DATE NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('completed', 'shipped', 'cancelled', 'refunded'))
);
CREATE TABLE order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    unit_price NUMERIC(10, 2) NOT NULL
);
CREATE TABLE employees (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    department TEXT NOT NULL,
    salary INTEGER NOT NULL
);
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_items_order ON order_items(order_id);
"""

FIRST = [
    "Aarav",
    "Priya",
    "Liam",
    "Emma",
    "Noah",
    "Olivia",
    "Mateo",
    "Sofia",
    "Kenji",
    "Yui",
    "Lukas",
    "Mia",
    "Arjun",
    "Ananya",
    "Lucas",
    "Chloe",
    "Omar",
    "Layla",
    "Diego",
    "Isabela",
]
LAST = [
    "Sharma",
    "Patel",
    "Smith",
    "Jones",
    "Garcia",
    "Muller",
    "Tanaka",
    "Silva",
    "Martin",
    "Brown",
    "Rossi",
    "Kim",
    "Nguyen",
    "Okafor",
    "Cohen",
]
COUNTRIES = ["IN", "US", "GB", "DE", "FR", "BR", "JP", "AU", "CA", "NL"]
CATALOG = {
    "Kitchen": [
        ("Kettle", 34.99),
        ("French press", 27.50),
        ("Chef knife", 59.00),
        ("Cutting board", 18.25),
        ("Spice rack", 22.00),
        ("Cast iron pan", 45.00),
    ],
    "Office": [
        ("Notebook", 6.50),
        ("Fountain pen", 38.00),
        ("Desk lamp", 41.99),
        ("Monitor stand", 29.95),
        ("Cable organiser", 9.99),
        ("Ergonomic mouse", 49.00),
    ],
    "Outdoor": [
        ("Water bottle", 15.00),
        ("Daypack", 64.00),
        ("Headlamp", 24.50),
        ("Camping mug", 11.75),
        ("Picnic blanket", 32.00),
        ("Trekking poles", 79.00),
    ],
    "Home": [
        ("Scented candle", 14.50),
        ("Throw pillow", 21.00),
        ("Wall clock", 36.00),
        ("Plant pot", 12.99),
        ("Photo frame", 16.00),
        ("Doormat", 19.50),
    ],
    "Tech": [
        ("USB-C hub", 39.99),
        ("Power bank", 44.00),
        ("Earbuds", 89.00),
        ("Phone stand", 13.50),
        ("Webcam", 69.00),
        ("Smart plug", 24.99),
    ],
}
STATUSES = ["completed"] * 14 + ["shipped"] * 3 + ["cancelled"] * 2 + ["refunded"]
DEPARTMENTS = ["Engineering", "Support", "Marketing", "Operations", "Finance"]


def build(path: Path) -> dict[str, int]:
    rng = random.Random(SEED)
    path.unlink(missing_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)

    customers = []
    for cid in range(1, 121):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        signup = START + timedelta(days=rng.randrange(0, 300))
        customers.append(
            (
                cid,
                f"{first} {last}",
                f"{first}.{last}.{cid}@example.com".lower(),
                rng.choice(COUNTRIES),
                signup.isoformat(),
            )
        )
    conn.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", customers)

    products = [
        (i, name, cat, price)
        for i, (cat, name, price) in enumerate(
            ((c, n, p) for c, items in CATALOG.items() for n, p in items), start=1
        )
    ]
    conn.executemany("INSERT INTO products VALUES (?, ?, ?, ?)", products)

    orders, items = [], []
    for oid in range(1, 401):
        cust = rng.choice(customers)
        signup = date.fromisoformat(cust[4])
        when = signup + timedelta(days=rng.randrange(0, 365))
        orders.append((oid, cust[0], when.isoformat(), rng.choice(STATUSES)))
        for product in rng.sample(products, k=rng.choice([1, 1, 2, 2, 3, 4])):
            items.append((len(items) + 1, oid, product[0], rng.choice([1, 1, 1, 2, 2, 3]), product[3]))
    conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", orders)
    conn.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?, ?)", items)

    employees = [
        (
            i,
            f"{rng.choice(FIRST)} {rng.choice(LAST)}",
            rng.choice(DEPARTMENTS),
            rng.randrange(45_000, 160_000, 500),
        )
        for i in range(1, 13)
    ]
    conn.executemany("INSERT INTO employees VALUES (?, ?, ?, ?)", employees)

    conn.commit()
    conn.close()
    return {
        "customers": len(customers),
        "products": len(products),
        "orders": len(orders),
        "order_items": len(items),
        "employees": len(employees),
    }


def main() -> None:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "demo.db").resolve()
    counts = build(path)
    print(f"Wrote {path}: " + ", ".join(f"{n} {t}" for t, n in counts.items()))
    print(f"Database URL: sqlite:///{path}")


if __name__ == "__main__":
    main()
