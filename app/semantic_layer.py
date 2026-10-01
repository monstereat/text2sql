"""Load and format the business semantic catalog for Text2SQL prompts."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from app.config import get_settings

_DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent.parent / "semantic_catalog.yaml"


def _catalog_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path).expanduser()
    configured_path = (
        os.environ.get("SEMANTIC_CATALOG_PATH") or get_settings().semantic_catalog_path
    )
    if configured_path:
        return Path(configured_path).expanduser()
    return _DEFAULT_CATALOG_PATH


def get_semantic_catalog(path: str | Path | None = None) -> dict[str, Any]:
    """Return the semantic catalog as JSON-serializable Python data.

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
        raise FileNotFoundError(f"语义目录文件不可读：{catalog_file}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"语义目录 YAML 格式无效：{catalog_file}") from exc

    if catalog is None:
        return {"terms": [], "dimensions": [], "metrics": [], "relationships": [], "examples": []}
    if not isinstance(catalog, dict):
        raise TypeError(f"语义目录顶层必须是对象：{catalog_file}")

    normalized: dict[str, Any] = {}
    for section in ("terms", "dimensions", "metrics", "relationships", "examples"):
        value = catalog.get(section, [])
        if not isinstance(value, list):
            raise TypeError(f"语义目录字段 {section!r} 必须是列表：{catalog_file}")
        if not all(isinstance(item, dict) for item in value):
            raise TypeError(f"语义目录字段 {section!r} 的每项必须是对象：{catalog_file}")
        normalized[section] = value
    return normalized


def get_semantic_context(path: str | Path | None = None) -> str:
    """Format catalog definitions as concise natural-language prompt context."""
    catalog = get_semantic_catalog(path)
    sections: list[str] = []

    if catalog["dimensions"]:
        lines = ["Dimension labels:"]
        lines.extend(
            f"- {item.get('field', '')}: {item.get('label', '')}"
            for item in catalog["dimensions"]
        )
        sections.append("\n".join(lines))

    if catalog["terms"]:
        lines = ["Business terms and aliases:"]
        for term in catalog["terms"]:
            aliases = ", ".join(str(alias) for alias in term.get("aliases", []))
            line = f"- {term.get('name', '')}"
            if aliases:
                line += f" (also called: {aliases})"
            if term.get("definition"):
                line += f": {term['definition']}"
            if term.get("expression"):
                line += f"; SQL meaning: {term['expression']}"
            lines.append(line)
        sections.append("\n".join(lines))

    if catalog["metrics"]:
        lines = ["Metric definitions (follow these business rules):"]
        for metric in catalog["metrics"]:
            line = f"- {metric.get('name', '')}: {metric.get('definition', '')}"
            if metric.get("expression"):
                line += f"; SQL expression: {metric['expression']}"
            if metric.get("filters"):
                line += f"; required filters: {metric['filters']}"
            if metric.get("tables"):
                line += "; tables: " + ", ".join(str(table) for table in metric["tables"])
            lines.append(line)
        sections.append("\n".join(lines))

    if catalog["relationships"]:
        lines = ["Business table relationships:"]
        for relationship in catalog["relationships"]:
            lines.append(
                f"- {relationship.get('from', '')} -> {relationship.get('to', '')}: "
                f"{relationship.get('join', '')}"
                + (f" ({relationship['description']})" if relationship.get("description") else "")
            )
        sections.append("\n".join(lines))

    if catalog["examples"]:
        lines = ["Representative business questions:"]
        for example in catalog["examples"]:
            question = example.get("question", "")
            meaning = example.get("meaning")
            lines.append(f"- {question}" + (f" => {meaning}" if meaning else ""))
        sections.append("\n".join(lines))

    return "\n\n".join(sections)
