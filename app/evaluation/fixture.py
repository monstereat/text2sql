"""Isolated demo fixture and dataset loading."""


from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine

from app.demo_data import seed_demo_data


def _deterministic_split(case_id: str) -> str:
    """Stable 80/20 development-holdout split to avoid reusing one tuning set."""

    digest = hashlib.sha256(case_id.encode("utf-8")).digest()
    return "holdout" if digest[0] % 5 == 0 else "development"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
            if not isinstance(value, dict):
                raise TypeError(f"{path}:{line_number}: each case must be a JSON object")
            cases.append(value)
    return cases


def _create_demo_engine(path: Path) -> Engine:
    """Create an isolated evaluation fixture without touching runtime MySQL."""
    engine = create_engine(f"sqlite:///{path}")
    seed_demo_data(engine)

    # Install this only after seeding so subsequent fixture connections are
    # query-only, including schema inspection and the regular query executor.
    @event.listens_for(engine, "connect")
    def set_query_only(dbapi_connection: Any, _connection_record: Any) -> None:
        dbapi_connection.execute("PRAGMA query_only = ON")

    engine.dispose()
    return engine


def _schema_for(engine: Engine) -> list[dict[str, Any]]:
    inspector = inspect(engine)
    schema = []
    for table_name in inspector.get_table_names():
        columns = inspector.get_columns(table_name)
        primary_keys = set(inspector.get_pk_constraint(table_name).get("constrained_columns") or [])
        foreign_keys = inspector.get_foreign_keys(table_name)
        schema.append(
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
    return schema
