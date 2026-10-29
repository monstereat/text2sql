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
    """用中文概述查询结果，并在数据适合时建议图表。

    这里只生成摘要和图表建议，不会改动查询数据。
    """
    # 空结果直接返回固定提示；没有数据时无从分析，也不建议图表。
    if not rows:
        return "查询未返回数据。", None

    # 单行结果：把「列名：值」逐项拼进摘要；只有一行数据，画图没有意义。
    if len(rows) == 1:
        row = rows[0]
        values = [
            f"{column}：{_display_value(row.get(column))}" for column in columns if column in row
        ]
        details = "；".join(values)
        summary = f"查询返回 1 行结果。{details}" if details else "查询返回 1 行结果。"
        return summary, None

    # 多行结果：先给出行数和字段清单，形成整体摘要。
    field_names = "、".join(columns) if columns else "无列信息"
    summary = f"查询返回 {len(rows)} 行结果，字段包括：{field_names}。"

    # 按取值类型把列分成两组：数值列可当图表指标，其余视为维度列。
    numeric_fields = [column for column in columns if _is_numeric_column(column, rows)]
    dimensions = [column for column in columns if column not in numeric_fields]
    # 只有「恰好 1 个维度列 + 至少 1 个数值列」的结构才适合生成图表建议。
    if len(dimensions) != 1 or not numeric_fields:
        return summary, None

    # 维度列是日期/时间时用折线图看趋势，否则用柱状图做类别对比。
    dimension = dimensions[0]
    chart_type = "line" if _is_date_dimension(dimension, rows) else "bar"
    chart_title = f"按{dimension}查看查询结果"
    # 每个数值字段各成一条系列，前端据此渲染多指标对比。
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
    # 用户明确只要表格时，丢弃已有图表建议，并把摘要里的建议文案同步删除。
    lowered = question.lower()
    if any(phrase in lowered for phrase in ("仅表格", "只要表格", "只看表格", "不要图表", "不需要图表")):
        if chart is not None:
            chart_type = "折线图" if chart["type"] == "line" else "柱状图"
            summary = summary.replace(
                f"建议使用{chart_type}展示{chart['x_field']}与数值字段的关系。", ""
            )
        return summary, None
    # 没有现成的图表建议时无事可做，原样返回。
    if chart is None:
        return summary, None

    # 从问题关键词里识别想要的图表类型：先查饼图，再折线图，最后柱状图。
    requested_type = None
    if any(phrase in lowered for phrase in ("饼图", "占比图", "pie chart")):
        requested_type = "pie"
    elif any(phrase in lowered for phrase in ("折线图", "趋势图", "line chart")):
        requested_type = "line"
    elif any(phrase in lowered for phrase in ("柱状图", "条形图", "bar chart")):
        requested_type = "bar"
    # 没提图表要求，或要求与现有建议一致时，无需改动。
    if requested_type is None or requested_type == chart["type"]:
        return summary, chart

    # 要求的类型与建议不同：替换图表类型，并把摘要中的建议措辞一并改写。
    updated_chart = {**chart, "type": requested_type}
    type_name = {"bar": "柱状图", "line": "折线图", "pie": "饼图"}[requested_type]
    old_type_name = "折线图" if chart["type"] == "line" else "柱状图"
    summary = summary.replace(
        f"建议使用{old_type_name}展示", f"按你的要求使用{type_name}展示"
    )
    return summary, updated_chart


def _is_numeric_column(column: str, rows: list[Mapping[str, Any]]) -> bool:
    """判断一列是否为数值列：所有非空取值都能当作数字时才算数值列。"""
    values = [row.get(column) for row in rows if row.get(column) is not None]
    return bool(values) and all(_is_numeric_value(value) for value in values)


def _is_numeric_value(value: Any) -> bool:
    """判断单个值能否当作数字：布尔不算，数值类型直接通过，字符串转 Decimal 验证。"""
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
    """判断维度列是否为日期/时间类型，用于决定推荐折线图还是柱状图。

    依次尝试：值本身是 date/datetime、字符串形如 ISO 日期、列名含时间词。
    """
    values = [row.get(column) for row in rows if row.get(column) is not None]
    if values and all(isinstance(value, (date, datetime)) for value in values):
        return True
    if values and all(_looks_like_iso_date(value) for value in values):
        return True
    lowered = column.lower()
    return any(token in lowered for token in ("date", "time", "日期", "时间"))


def _looks_like_iso_date(value: Any) -> bool:
    """判断字符串是否形如 ISO 8601 的日期或时间戳（如 2024-01-01、2024-01-01T08:00:00Z）。"""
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
    """把任意结果值转成适合放进中文摘要的字符串；空值和日期有专门表示。"""
    if value is None:
        return "空值"
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)
