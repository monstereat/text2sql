"""Load the business metric catalog for Text2SQL prompts."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from app.config import get_settings

# 指标目录只记录业务指标口径；表、字段、外键从实时数据库 Schema 读取。
_DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent.parent.parent / "semantic_catalog.yaml"


def _catalog_path(path: str | Path | None = None) -> Path:
    """确定目录文件位置：显式参数 > 环境变量 > 配置项 > 项目根默认路径。"""
    if path is not None:
        return Path(path).expanduser()
    configured_path = (
        os.environ.get("SEMANTIC_CATALOG_PATH") or get_settings().semantic_catalog_path
    )
    if configured_path:
        return Path(configured_path).expanduser()
    return _DEFAULT_CATALOG_PATH


def get_semantic_catalog(path: str | Path | None = None) -> dict[str, Any]:
    """Return metric definitions as JSON-serializable Python data.

    An explicit ``path`` takes precedence over ``SEMANTIC_CATALOG_PATH``. When
    neither is supplied, the project-root ``semantic_catalog.yaml`` is used.
    The file is read on each call so a running development process can pick up
    catalog edits without restarting.
    """
    catalog_file = _catalog_path(path)
    try:
        with catalog_file.open(encoding="utf-8") as source:
            catalog = yaml.safe_load(source)
    except OSError as exc:
        raise FileNotFoundError(f"指标目录文件不可读：{catalog_file}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"指标目录 YAML 格式无效：{catalog_file}") from exc

    # 空文件返回全空目录而不是报错，方便从零开始编写目录。
    if catalog is None:
        return {"metrics": []}
    if not isinstance(catalog, dict):
        raise TypeError(f"指标目录顶层必须是对象：{catalog_file}")

    metrics = catalog.get("metrics", [])
    if not isinstance(metrics, list) or not all(isinstance(item, dict) for item in metrics):
        raise TypeError(f"指标目录字段 'metrics' 必须是对象列表：{catalog_file}")
    return {"metrics": metrics}
