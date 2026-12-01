"""Expected intent and result comparison helpers."""


from __future__ import annotations

import json
import math
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from app.domain.schemas import BusinessQuerySpec
from app.domain.semantic_layer import get_semantic_catalog


def _values_equal(
    actual: Any, expected: Any, *, abs_tol: float = 1e-9, rel_tol: float = 1e-9
) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return math.isclose(float(actual), float(expected), rel_tol=rel_tol, abs_tol=abs_tol)
    if isinstance(actual, str) and isinstance(expected, (int, float)):
        try:
            actual_decimal = Decimal(actual)
            expected_decimal = Decimal(str(expected))
            tolerance = max(abs(expected_decimal) * Decimal(str(rel_tol)), Decimal(str(abs_tol)))
            return abs(actual_decimal - expected_decimal) <= tolerance
        except InvalidOperation:
            return False
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _values_equal(actual[key], expected[key], abs_tol=abs_tol, rel_tol=rel_tol)
            for key in actual
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _values_equal(left, right, abs_tol=abs_tol, rel_tol=rel_tol)
            for left, right in zip(actual, expected)
        )
    return actual == expected


def _intent_matches(
    actual: BusinessQuerySpec, expected_data: dict[str, Any], sql: str | None = None
) -> bool:
    expected = BusinessQuerySpec.model_validate(expected_data)
    actual_value = actual.model_dump(mode="json")
    expected_value = expected.model_dump(mode="json")
    required_metric_filters = _metric_filter_keys(actual, expected)
    actual_filters = {
        _filter_key(item) for item in actual_value["filters"]
    } - required_metric_filters
    expected_filters = {
        _filter_key(item) for item in expected_value["filters"]
    } - required_metric_filters
    return (
        sorted(item.casefold() for item in actual_value["metrics"])
        == sorted(item.casefold() for item in expected_value["metrics"])
        and sorted(item.casefold() for item in actual_value["dimensions"])
        == sorted(item.casefold() for item in expected_value["dimensions"])
        and _time_ranges_match(actual_value["time_range"], expected_value["time_range"])
        and actual_filters == expected_filters
        and _orders_match(actual_value["order_by"], expected_value["order_by"], sql)
        and actual_value["limit"] == expected_value["limit"]
    )


def _metric_filter_keys(*specs: BusinessQuerySpec) -> set[tuple[str, str, str]]:
    metrics = get_semantic_catalog().get("metrics", [])
    requested = {
        name.casefold()
        for spec in specs
        for name in spec.metrics
    }
    keys = set()
    for metric in metrics:
        metric_names = {
            str(value).casefold()
            for value in (metric.get("name"), metric.get("label"), *metric.get("aliases", []))
            if value
        }
        if not (requested & metric_names):
            continue
        raw_filter = metric.get("filters")
        if not raw_filter:
            continue
        try:
            filters = BusinessQuerySpec.model_validate({"filters": [raw_filter]}).filters
        except (TypeError, ValueError):
            continue
        keys.update(_filter_key(item.model_dump(mode="json")) for item in filters)
    return keys


def _orders_match(
    actual: list[dict[str, Any]], expected: list[dict[str, Any]], sql: str | None
) -> bool:
    if sql is None:
        return actual == expected
    aliases = _select_alias_sources(sql)
    normalized_actual = [
        {**item, "field": aliases.get(str(item["field"]).casefold(), item["field"])}
        for item in actual
    ]
    normalized_expected = [
        {**item, "field": aliases.get(str(item["field"]).casefold(), item["field"])}
        for item in expected
    ]
    return normalized_actual == normalized_expected


def _dimension_source(expression: exp.Expression, tables: list[exp.Table]) -> str | None:
    # Aggregates retain their metric identity. Only a projected source column or
    # an accepted date-grain expression can normalize to its dimension field.
    date_expression = isinstance(expression, exp.Func) and expression.sql_name() in {
        "DATE", "DATE_TRUNC", "TIMESTAMP_TRUNC", "TIME_TO_STR", "TS_OR_DS_TO_DATE",
    }
    if not isinstance(expression, exp.Column) and not date_expression:
        return None
    if expression.find(exp.AggFunc) is not None:
        return None
    columns = list(expression.find_all(exp.Column))
    if len(columns) != 1:
        return None
    column = columns[0]
    aliases = {table.alias_or_name.casefold(): table.name.casefold() for table in tables}
    if column.table:
        table = aliases.get(column.table.casefold(), column.table.casefold())
    elif len(tables) == 1:
        table = tables[0].name.casefold()
    else:
        table = ""
    return f"{table}.{column.name.casefold()}" if table else column.name.casefold()


def _select_alias_sources(sql: str) -> dict[str, str]:
    try:
        query = sqlglot.parse_one(sql, read="sqlite")
    except ParseError:
        return {}
    tables = list(query.find_all(exp.Table))
    aliases = {}
    for item in query.expressions:
        if not isinstance(item, exp.Alias):
            continue
        source = _dimension_source(item.this, tables)
        if source is not None:
            aliases[item.alias.casefold()] = source
    return aliases


def _time_ranges_match(actual: dict[str, Any] | None, expected: dict[str, Any] | None) -> bool:
    if actual == expected:
        return True
    if actual is None or expected is None:
        return False
    if (
        str(actual.get("field") or "").casefold()
        != str(expected.get("field") or "").casefold()
        or actual.get("start") != expected.get("start")
    ):
        return False

    if actual.get("end") is None and expected.get("end") is None:
        return True

    # These are equivalent for date-only ranges: [2026-09-01, 2026-10-01)
    # and [2026-09-01, 2026-09-30]. Keep timestamp ranges exact.
    try:
        actual_end = date.fromisoformat(actual["end"])
        expected_end = date.fromisoformat(expected["end"])
    except (KeyError, TypeError, ValueError):
        return False
    return (
        actual.get("end_inclusive") is False
        and expected.get("end_inclusive") is True
        and actual_end == expected_end + timedelta(days=1)
    ) or (
        expected.get("end_inclusive") is False
        and actual.get("end_inclusive") is True
        and expected_end == actual_end + timedelta(days=1)
    )


def _filter_key(item: dict[str, Any]) -> tuple[str, str, str]:
    operator = str(item["operator"]).casefold()
    value = item["value"]
    if operator in {"in", "not_in"} and isinstance(value, list):
        # Membership is a set: order and duplicate members do not change it.
        # Serialize each member before sorting to preserve JSON value types.
        serialized = json.dumps(sorted({
            json.dumps(member, sort_keys=True, ensure_ascii=False) for member in value
        }), ensure_ascii=False)
    else:
        serialized = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return str(item["field"]).casefold(), operator, serialized


def _rows_equal(
    actual: list[dict[str, Any]], expected: list[dict[str, Any]], comparison: dict[str, Any]
) -> bool:
    tolerances = {
        "abs_tol": float(comparison.get("abs_tol", 1e-9)),
        "rel_tol": float(comparison.get("rel_tol", 1e-9)),
    }
    if comparison.get("row_order", "ordered") == "ordered":
        return _values_equal(actual, expected, **tolerances)
    # Match as a multiset, preserving duplicate counts and numeric tolerances.
    remaining = list(actual)
    for expected_row in expected:
        for index, actual_row in enumerate(remaining):
            if _values_equal(actual_row, expected_row, **tolerances):
                remaining.pop(index)
                break
        else:
            return False
    return not remaining


def _result_matches_expected(
    rows: list[dict[str, Any]],
    expected_rows: list[dict[str, Any]],
    sql: str,
    columns: list[str],
    expected_spec_data: dict[str, Any] | None,
    comparison: dict[str, Any] | None = None,
    expected_columns: list[str] | None = None,
) -> bool:
    comparison = comparison or {}
    targets = expected_columns or (list(expected_rows[0]) if expected_rows else [])
    aliases = comparison.get("column_aliases", {})
    projection_map = _projection_map(sql, columns)
    target_sources = {}
    if expected_spec_data:
        spec = BusinessQuerySpec.model_validate(expected_spec_data)
        metric_columns = {name.casefold() for name in spec.metrics}
        dimension_targets = [name for name in targets if name.casefold() not in metric_columns]
        if len(dimension_targets) == len(spec.dimensions):
            target_sources = dict(zip(dimension_targets, spec.dimensions, strict=True))

    source_columns = {}
    for target in targets:
        allowed_aliases = aliases.get(target, [])
        if isinstance(allowed_aliases, str):
            allowed_aliases = [allowed_aliases]
        candidates = [target, *allowed_aliases]
        source = target_sources.get(target)
        if source and source.casefold() in projection_map:
            candidates.append(projection_map[source.casefold()])
        source_name = next((candidate for candidate in candidates if candidate in columns), None)
        if source_name is None:
            return False
        source_columns[target] = source_name
    normalized = [
        {target: row[source] for target, source in source_columns.items()}
        for row in rows
    ] if targets else rows
    return _rows_equal(normalized, expected_rows, comparison)


def _projection_map(sql: str, columns: list[str]) -> dict[str, str]:
    try:
        query = sqlglot.parse_one(sql, read="sqlite")
    except ParseError:
        return {}
    tables = list(query.find_all(exp.Table))
    projections = {}
    actual_columns = {column.casefold(): column for column in columns}
    for item in query.expressions:
        expression = item.this if isinstance(item, exp.Alias) else item
        output_name = item.alias if isinstance(item, exp.Alias) else (
            expression.name if isinstance(expression, exp.Column) else ""
        )
        if output_name.casefold() not in actual_columns:
            continue
        source = _dimension_source(expression, tables)
        if source is not None:
            projections[source] = actual_columns[output_name.casefold()]
            if len(tables) == 1:
                projections[source.rsplit(".", 1)[-1]] = actual_columns[output_name.casefold()]
    return projections


def _score(numerator: int, denominator: int) -> dict[str, int | float | None]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": numerator / denominator if denominator else None,
    }


def _expected_queries(case: dict[str, Any]) -> list[dict[str, Any]]:
    return case.get("expected_queries", [case])
