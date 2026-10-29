"""File-backed shared definitions for reusable read-only query views."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from uuid import uuid4

# 常用视图保存为 JSON 文件而非数据库表：结构简单、便于直接查看和备份。
# JSON 文件没有数据库那样的并发控制，因此用进程内 Lock 让读写串行化，
# 并靠“临时文件 + 原子替换”保证任何时候文件内容都是完整有效的 JSON。
VIEWS_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "saved_views.json"
_LOCK = Lock()


class SavedViewNotFound(Exception):
    """按 id 找不到对应视图时抛出；API 层据此返回 404 类错误。"""


def list_views() -> list[dict]:
    """返回全部已保存视图；读取也加锁，让读写操作串行、避免交错。"""
    with _LOCK:
        return _read_views()


def get_view(view_id: str) -> dict:
    """按 id 查找单个视图；不存在时抛出 SavedViewNotFound。"""
    for item in list_views():
        if item["id"] == view_id:
            return item
    raise SavedViewNotFound(view_id)


def create_view(
    *, name: str, question: str, sql: str, query_spec: dict,
    columns: list[str], column_kinds: dict[str, str],
    filter_description: str, page_dsl: dict,
    insights_requested: bool = False,
    schema_signature: list[dict] | None = None,
) -> dict:
    """保存一个新视图并生成唯一 id；调用方需已完成语义校验与用户确认。"""
    with _LOCK:
        items = _read_views()
        # 视图固化了原始问题、SQL、列信息和整页 DSL，运行时据此查询并渲染页面。
        item = {
            "id": uuid4().hex,
            "name": name,
            "question": question,
            "sql": sql,
            "query_spec": query_spec,
            "columns": columns,
            "column_kinds": column_kinds,
            "filter_description": filter_description,
            "page_dsl": page_dsl,
            "insights_requested": insights_requested,
            "created_at": datetime.now(UTC).isoformat(),
        }
        # 保存时记录 SQL 所依赖的源表结构；老视图没有此字段时仍可继续读取。
        if schema_signature is not None:
            item["schema_signature"] = schema_signature
        items.append(item)
        _write_views(items)
        return item


def _read_views() -> list[dict]:
    """读取并校验 JSON 内容；文件不存在视为空列表，格式损坏则报错提示。"""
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
    """先写入临时文件再整体替换，避免中断时留下只写了一半的 JSON。"""
    VIEWS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=VIEWS_PATH.parent, delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(items, temporary_file, ensure_ascii=False, indent=2)
            temporary_file.write("\n")
        # os.replace 是原子操作：目标文件要么保持旧内容、要么变成完整新内容。
        os.replace(temporary_path, VIEWS_PATH)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
