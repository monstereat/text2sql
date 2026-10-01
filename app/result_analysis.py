"""Small, deterministic summaries and chart hints for query results."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from numbers import Real
from typing import Any


def analyze_result(
    rows: list[Mapping[str, Any]], columns: list[str]
) -> tuple[str, dict[str, Any] | None]:
    """Summarize rows in Chinese and suggest a simple chart when suitable.

    Chart output is a JSON-serializable configuration. The caller can provide
    the query rows separately to its chart renderer.
    """
    if not rows:
        return "查询未返回数据。", None

    if len(rows) == 1:
        row = rows[0]
        values = [
            f"{column}：{_display_value(row.get(column))}" for column in columns if column in row
        ]
        details = "；".join(values)
        summary = f"查询返回 1 行结果。{details}" if details else "查询返回 1 行结果。"
        return summary, None

    field_names = "、".join(columns) if columns else "无列信息"
    summary = f"查询返回 {len(rows)} 行结果，字段包括：{field_names}。"

    numeric_fields = [column for column in columns if _is_numeric_column(column, rows)]
    dimensions = [column for column in columns if column not in numeric_fields]
    if len(dimensions) != 1 or not numeric_fields:
        return summary, None

    dimension = dimensions[0]
    chart_type = "line" if _is_date_dimension(dimension, rows) else "bar"
    chart_title = f"按{dimension}查看查询结果"
    series = [{"name": field, "field": field} for field in numeric_fields]
    summary += (
        f"建议使用{'折线图' if chart_type == 'line' else '柱状图'}展示{dimension}与数值字段的关系。"
    )
    return summary, {
        "type": chart_type,
        "title": chart_title,
        "x_field": dimension,
        "series": series,
    }


def apply_chart_preference(
    question: str, summary: str, chart: dict[str, Any] | None
) -> tuple[str, dict[str, Any] | None]:
    """Apply explicit chart requests while keeping the result table available."""
    lowered = question.lower()
    if any(phrase in lowered for phrase in ("仅表格", "只要表格", "只看表格", "不要图表", "不需要图表")):
        if chart is not None:
            chart_type = "折线图" if chart["type"] == "line" else "柱状图"
            summary = summary.replace(
                f"建议使用{chart_type}展示{chart['x_field']}与数值字段的关系。", ""
            )
        return summary, None
    if chart is None:
        return summary, None

    requested_type = None
    if any(phrase in lowered for phrase in ("饼图", "占比图", "pie chart")):
        requested_type = "pie"
    elif any(phrase in lowered for phrase in ("折线图", "趋势图", "line chart")):
        requested_type = "line"
    elif any(phrase in lowered for phrase in ("柱状图", "条形图", "bar chart")):
        requested_type = "bar"
    if requested_type is None or requested_type == chart["type"]:
        return summary, chart

    updated_chart = {**chart, "type": requested_type}
    type_name = {"bar": "柱状图", "line": "折线图", "pie": "饼图"}[requested_type]
    old_type_name = "折线图" if chart["type"] == "line" else "柱状图"
    summary = summary.replace(
        f"建议使用{old_type_name}展示", f"按你的要求使用{type_name}展示"
    )
    return summary, updated_chart


def _is_numeric_column(column: str, rows: list[Mapping[str, Any]]) -> bool:
    values = [row.get(column) for row in rows if row.get(column) is not None]
    return bool(values) and all(_is_numeric_value(value) for value in values)


def _is_numeric_value(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (Real, Decimal)):
        return True
    if isinstance(value, str):
        try:
            return Decimal(value).is_finite()
        except InvalidOperation:
            return False
    return False


def _is_date_dimension(column: str, rows: list[Mapping[str, Any]]) -> bool:
    values = [row.get(column) for row in rows if row.get(column) is not None]
    if values and all(isinstance(value, (date, datetime)) for value in values):
        return True
    if values and all(_looks_like_iso_date(value) for value in values):
        return True
    lowered = column.lower()
    return any(token in lowered for token in ("date", "time", "日期", "时间"))


def _looks_like_iso_date(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        # SQL results commonly serialize dates as YYYY-MM-DD and timestamps
        # as ISO 8601 strings, with an optional timezone suffix.
        normalized = value.replace("Z", "+00:00")
        try:
            datetime.fromisoformat(normalized)
        except ValueError:
            date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _display_value(value: Any) -> str:
    if value is None:
        return "空值"
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)
