"""File-backed shared definitions for reusable read-only query views."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from uuid import uuid4

VIEWS_PATH = Path(__file__).resolve().parent.parent / "data" / "saved_views.json"
_LOCK = Lock()


class SavedViewNotFound(Exception):
    pass


def list_views() -> list[dict]:
    with _LOCK:
        return _read_views()


def get_view(view_id: str) -> dict:
    for item in list_views():
        if item["id"] == view_id:
            return item
    raise SavedViewNotFound(view_id)


def create_view(
    *, name: str, question: str, sql: str, query_spec: dict,
    columns: list[str], column_kinds: dict[str, str],
    filter_description: str, filter_dsl: dict,
) -> dict:
    with _LOCK:
        items = _read_views()
        item = {
            "id": uuid4().hex,
            "name": name,
            "question": question,
            "sql": sql,
            "query_spec": query_spec,
            "columns": columns,
            "column_kinds": column_kinds,
            "filter_description": filter_description,
            "filter_dsl": filter_dsl,
            "created_at": datetime.now(UTC).isoformat(),
        }
        items.append(item)
        _write_views(items)
        return item


def _read_views() -> list[dict]:
    if not VIEWS_PATH.exists():
        return []
    try:
        data = json.loads(VIEWS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("常用视图文件无法读取，请检查 data/saved_views.json。") from exc
    if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
        raise RuntimeError("常用视图文件格式无效，请检查 data/saved_views.json。")
    return data


def _write_views(items: list[dict]) -> None:
    VIEWS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=VIEWS_PATH.parent, delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(items, temporary_file, ensure_ascii=False, indent=2)
            temporary_file.write("\n")
        os.replace(temporary_path, VIEWS_PATH)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
