from functools import lru_cache
from pathlib import Path

from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Engine

from app.config import get_settings


def _prepare_sqlite_path(url: str) -> None:
    if not url.startswith("sqlite:") or url in {"sqlite://", "sqlite:///:memory:"}:
        return
    database_path = url.removeprefix("sqlite:///").split("?", 1)[0]
    Path(database_path).parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_query_engine() -> Engine:
    url = get_settings().database_url
    _prepare_sqlite_path(url)
    connect_args = {"check_same_thread": False} if url.startswith("sqlite:") else {}
    engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True)
    if url.startswith("sqlite:"):
        from sqlalchemy import event

        @event.listens_for(engine, "connect")
        def set_sqlite_read_only(dbapi_connection, _connection_record) -> None:
            dbapi_connection.execute("PRAGMA query_only = ON")

    return engine


def get_schema() -> list[dict]:
    inspector = inspect(get_query_engine())
    tables = []
    for table_name in inspector.get_table_names():
        columns = inspector.get_columns(table_name)
        primary_keys = set(inspector.get_pk_constraint(table_name).get("constrained_columns") or [])
        foreign_keys = inspector.get_foreign_keys(table_name)
        tables.append(
            {
                "name": table_name,
                "columns": [
                    {
                        "name": column["name"],
                        "type": str(column["type"]),
                        "nullable": column["nullable"],
                        "primary_key": column["name"] in primary_keys,
                    }
                    for column in columns
                ],
                "relationships": [
                    {
                        "columns": foreign_key["constrained_columns"],
                        "references_table": foreign_key["referred_table"],
                        "references_columns": foreign_key["referred_columns"],
                    }
                    for foreign_key in foreign_keys
                ],
            }
        )
    return tables
