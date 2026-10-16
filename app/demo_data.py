"""演示数据初始化：向 SQLite 演示库建两张表并插入少量客户与订单样例。"""

from sqlalchemy import Engine, text


def seed_demo_data(engine: Engine) -> None:
    """建表并插入演示数据；脚本幂等，重复执行不会产生重复行。"""
    # begin() 开启事务：下面所有语句要么一起成功，要么一起回滚。
    with engine.begin() as connection:
        # 两张表构成最小业务场景：客户表 + 订单表，经外键 customer_id 关联。
        # IF NOT EXISTS / INSERT OR IGNORE 让脚本可以安全地重复运行。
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
