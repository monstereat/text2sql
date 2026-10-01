import time
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Engine, text


class UnsupportedDialectError(Exception):
    pass


def execute_readonly(
    engine: Engine, sql: str, max_rows: int, timeout_seconds: int,
    parameters: dict | None = None,
) -> tuple[list[str], list[dict], bool]:
    if engine.dialect.name not in {"sqlite", "postgresql", "mysql"}:
        raise UnsupportedDialectError(f"暂不支持只读查询方言：{engine.dialect.name}")
    with engine.connect() as connection:
        raw_connection = None
        if engine.dialect.name == "sqlite":
            raw_connection = connection.connection.driver_connection
            raw_connection.execute("PRAGMA query_only = ON")
            deadline = time.monotonic() + timeout_seconds
            raw_connection.set_progress_handler(
                lambda: 1 if time.monotonic() > deadline else 0, 1000
            )
        elif engine.dialect.name == "postgresql":
            connection.execute(text("SET TRANSACTION READ ONLY"))
            connection.execute(
                text("SELECT set_config('statement_timeout', :timeout, true)"),
                {"timeout": f"{timeout_seconds * 1000}ms"},
            )
        elif engine.dialect.name == "mysql":
            connection.exec_driver_sql("START TRANSACTION READ ONLY")
            connection.exec_driver_sql(
                f"SET SESSION MAX_EXECUTION_TIME = {int(timeout_seconds * 1000)}"
            )
        try:
            result = connection.execute(text(sql), parameters or {})
            columns = list(result.keys())
            rows = [
                {
                    key: value.isoformat()
                    if isinstance(value, (datetime, date))
                    else str(value)
                    if isinstance(value, Decimal)
                    else value
                    for key, value in row._mapping.items()
                }
                for row in result.fetchmany(max_rows + 1)
            ]
        finally:
            if raw_connection is not None:
                raw_connection.set_progress_handler(None, 0)
    truncated = len(rows) > max_rows
    return columns, rows[:max_rows], truncated
