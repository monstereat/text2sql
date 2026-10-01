from sqlalchemy import Engine, text


def seed_demo_data(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                "city TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
        )
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL, "
                "amount REAL NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, "
                "FOREIGN KEY(customer_id) REFERENCES customers(id))"
            )
        )
        connection.execute(
            text(
                "INSERT OR IGNORE INTO customers VALUES "
                "(1, 'Alice', 'Shanghai', '2026-09-01'), "
                "(2, 'Bob', 'Beijing', '2026-09-02'), "
                "(3, 'Chen', 'Shanghai', '2026-09-04')"
            )
        )
        connection.execute(
            text(
                "INSERT OR IGNORE INTO orders VALUES "
                "(1, 1, 120.5, 'paid', '2026-09-05'), "
                "(2, 1, 80, 'refunded', '2026-09-08'), "
                "(3, 2, 310, 'paid', '2026-09-09'), "
                "(4, 3, 205, 'paid', '2026-09-10')"
            )
        )
