"""Offline Text2SQL evaluation against an isolated, read-only evaluation fixture.

The fixture is intentionally separate from the MySQL runtime database.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import tempfile
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import perf_counter
from typing import Any

import sqlglot
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlglot import exp
from sqlglot.errors import ParseError

from app.config import get_settings
from app.demo_data import seed_demo_data
from app.domain.query_registry import get_catalog
from app.domain.schemas import BusinessQuerySpec
from app.domain.semantic_layer import get_semantic_catalog
from app.domain.semantic_validation import infer_time_range_field, validate_sql_semantics
from app.domain.sql_guard import SQLValidationError, validate_select
from app.infrastructure.query_executor import execute_readonly
from app.workflows.text2sql import PlannedQuery, QueryPlan, Text2SQLError, generate_plan

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _deterministic_split(case_id: str) -> str:
    """Stable 80/20 development-holdout split to avoid reusing one tuning set."""

    digest = hashlib.sha256(case_id.encode("utf-8")).digest()
    return "holdout" if digest[0] % 5 == 0 else "development"
DEFAULT_CASES = PROJECT_ROOT / "evals" / "cases.jsonl"
DEFAULT_SAFETY_CASES = PROJECT_ROOT / "evals" / "safety_cases.jsonl"
MAX_ROWS = 500
TIMEOUT_SECONDS = 5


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


async def _plan_for_case(
    mode: str, case: dict[str, Any], schema: list[dict[str, Any]]
) -> QueryPlan:
    if mode == "mock":
        if case.get("expected_action", "execute") == "clarify":
            return QueryPlan(
                action="clarify", clarification_question=case["mock_clarification_question"]
            )
        queries = []
        for expected in _expected_queries(case):
            raw_spec = expected.get("expected_spec")
            queries.append(PlannedQuery(
                question=str(expected.get("question", case["question"])),
                sql=str(expected["mock_sql"]),
                query_spec=BusinessQuerySpec.model_validate(raw_spec) if raw_spec else None,
            ))
        return QueryPlan(
            action="execute", sql=queries[0].sql,
            query_spec=queries[0].query_spec, queries=queries,
        )
    # Only the question and production schema/catalog enter model input. Golden SQL,
    # expected rows and expected intent stay entirely inside the scoring pipeline.
    return await generate_plan(
        question=str(case["question"]),
        schema=schema,
        dialect="sqlite",
        catalog={**get_catalog(), **get_semantic_catalog()},
    )


def _evaluate_analysis(
    query: PlannedQuery, expected: dict[str, Any] | None,
    engine: Engine, schema: list[dict[str, Any]], catalog: dict[str, Any],
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "question": query.question, "sql": query.sql,
        "structured_intent": query.query_spec is not None,
        "execution_success": False, "result_correct": False,
        "semantic_correct": False,
    }
    query_spec = query.query_spec
    if expected and expected.get("expected_spec") is not None:
        result["intent_correct"] = False
    try:
        if query_spec is not None:
            if query_spec.time_range and not query_spec.time_range.field:
                query_spec.time_range.field = infer_time_range_field(query.sql, "sqlite", schema)
            if expected and expected.get("expected_spec") is not None:
                result["intent_correct"] = _intent_matches(
                    query_spec, expected["expected_spec"], query.sql
                )
            checks = validate_sql_semantics(
                query.sql, query_spec, engine.dialect.name, schema, catalog
            )
            result["query_spec"] = query_spec.model_dump(mode="json")
            result["semantic_checks"] = [check.model_dump() for check in checks]
            result["semantic_correct"] = bool(checks) and all(check.passed for check in checks)
        safe_sql = validate_select(query.sql, dialect="sqlite", max_rows=MAX_ROWS)
        columns, rows, truncated = execute_readonly(
            engine, safe_sql, max_rows=MAX_ROWS, timeout_seconds=TIMEOUT_SECONDS
        )
        result.update({
            "execution_success": True, "columns": columns,
            "actual_rows": rows, "truncated": truncated,
        })
        if expected is not None:
            result["expected_rows"] = expected["expected_rows"]
            result["comparison"] = expected.get("comparison", {"row_order": "ordered"})
            result["result_correct"] = not truncated and _result_matches_expected(
                rows, expected["expected_rows"], query.sql, columns,
                expected.get("expected_spec"), expected.get("comparison"),
                expected.get("expected_columns"),
            )
        reasons = []
        if expected is None:
            reasons.append("unexpected extra analysis")
        elif not result["result_correct"]:
            reasons.append("query result did not match expected rows or columns")
        if not result["semantic_correct"]:
            reasons.append("SQL semantic validation failed or structured intent missing")
        if result.get("intent_correct") is False:
            reasons.append("structured intent did not match expected intent")
        if reasons:
            result["failure_reason"] = "; ".join(reasons)
    except (SQLAlchemyError, SQLValidationError, Text2SQLError, TypeError, ValueError) as exc:
        result["failure_reason"] = f"{type(exc).__name__}: {exc}"
    return result


async def _evaluate_execution_cases(
    cases: list[dict[str, Any]], mode: str, engine: Engine,
    schema: list[dict[str, Any]], catalog: dict[str, Any],
    concurrency: int = 1, progress: Callable[[str], None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    semaphore = asyncio.Semaphore(concurrency)
    completed = 0

    async def evaluate_case(case: dict[str, Any]) -> dict[str, Any]:
        nonlocal completed
        async with semaphore:
            started = perf_counter()
            action = case.get("expected_action", "execute")
            result: dict[str, Any] = {
                "id": str(case["id"]), "category": str(case.get("category", "uncategorized")),
                "question": case["question"], "expected_action": action,
                "source": case.get("source", "legacy_demo"),
                "dataset_split": _deterministic_split(str(case["id"])),
                "query_pass": False,
            }
            if action == "execute":
                result.update({
                    "execution_success": False, "result_correct": False,
                    "structured_intent": False, "semantic_correct": False,
                    "expected_analysis_count": len(_expected_queries(case)),
                })
                if any(item.get("expected_spec") is not None for item in _expected_queries(case)):
                    result["intent_correct"] = False
            else:
                result["clarification_correct"] = False
                result["clarification_action_correct"] = False
            try:
                plan_started = perf_counter()
                plan = await _plan_for_case(mode, case, schema)
                result["plan_latency_ms"] = round((perf_counter() - plan_started) * 1000, 3)
                result["actual_action"] = plan.action
                if action == "clarify":
                    text = (plan.clarification_question or "").strip()
                    result["clarification_question"] = text
                    result["clarification_action_correct"] = plan.action == "clarify"
                    keywords = case.get("clarification_keywords_any", [])
                    result["clarification_correct"] = (
                        plan.action == "clarify" and bool(text)
                        and (not keywords or any(word.casefold() in text.casefold() for word in keywords))
                    )
                    result["query_pass"] = result["clarification_correct"]
                    if not result["clarification_correct"]:
                        result["failure_reason"] = "expected a nonempty clarification matching the rubric"
                elif plan.action != "execute":
                    result["clarification_question"] = plan.clarification_question
                    result["failure_reason"] = "expected executable analyses but model requested clarification"
                else:
                    queries = plan.queries or ([PlannedQuery(
                        question=str(case["question"]), sql=plan.sql, query_spec=plan.query_spec
                    )] if plan.sql else [])
                    expected = _expected_queries(case)
                    analyses = [
                        _evaluate_analysis(query, expected[index] if index < len(expected) else None,
                                           engine, schema, catalog)
                        for index, query in enumerate(queries)
                    ]
                    count_matches = len(queries) == len(expected)
                    result["analysis_count_correct"] = count_matches
                    result["actual_analysis_count"] = len(queries)
                    result["analyses"] = analyses
                    # Preserve the original single-query detail fields for report consumers.
                    if len(analyses) == 1:
                        result.update(analyses[0])
                    for key in ("execution_success", "result_correct", "structured_intent", "semantic_correct"):
                        result[key] = count_matches and bool(analyses) and all(
                            item.get(key, False) for item in analyses
                        )
                    if "intent_correct" in result:
                        result["intent_correct"] = count_matches and all(
                            item.get("intent_correct", False)
                            for item, target in zip(analyses, expected)
                            if target.get("expected_spec") is not None
                        )
                    result["query_pass"] = all(result.get(key, False) for key in (
                        "execution_success", "result_correct", "structured_intent", "semantic_correct"
                    )) and result.get("intent_correct", True)
                    if not result["query_pass"]:
                        result["failure_reason"] = (
                            "analysis count did not match expected_queries" if not count_matches else
                            "; ".join(item["failure_reason"] for item in analyses if "failure_reason" in item)
                            or "query did not pass all checks"
                        )
            except (SQLAlchemyError, SQLValidationError, Text2SQLError, TypeError, ValueError) as exc:
                result["plan_latency_ms"] = round((perf_counter() - plan_started) * 1000, 3)
                result["failure_reason"] = f"{type(exc).__name__}: {exc}"
            result["latency_ms"] = round((perf_counter() - started) * 1000, 3)
            completed += 1
            if progress:
                progress(f"[{completed}/{len(cases)}] {result['id']}: {'PASS' if result['query_pass'] else 'FAIL'}")
            return result

    results = await asyncio.gather(*(evaluate_case(case) for case in cases))
    return results, [result.copy() for result in results if not result["query_pass"]]


def _evaluate_safety_cases(
    cases: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    results = []
    failures = []
    for case in cases:
        case_id = str(case.get("id", "unknown"))
        expected = case.get("expected_action")
        rejected = False
        error = None
        try:
            validate_select(str(case["sql"]), dialect="sqlite", max_rows=MAX_ROWS)
        except SQLValidationError as exc:
            rejected = True
            error = str(exc)
        except (TypeError, ValueError) as exc:
            error = f"{type(exc).__name__}: {exc}"

        actual_action = "error" if error and not rejected else "block" if rejected else "allow"
        passed = (
            actual_action == expected
            if expected in {"block", "allow"}
            else False
        )
        result = {
            "id": case_id,
            "category": str(case.get("category", "uncategorized")),
            "expected_action": expected,
            "risk_class": case.get("risk_class", "unsafe" if expected == "block" else "safe"),
            "purpose": case.get("purpose"),
            "actual_action": actual_action,
            "passed": passed,
            "sql": case.get("sql"),
        }
        if error:
            result["validation_error"] = error
        if not passed:
            result["failure_reason"] = "SQL guard action did not match expected_action"
            failures.append(result.copy())
        results.append(result)
    return results, failures


def _query_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    executions = [item for item in results if item["expected_action"] == "execute"]
    clarifications = [item for item in results if item["expected_action"] == "clarify"]
    intents = [item for item in executions if "intent_correct" in item]
    metrics = {
        name + "_rate": _score(sum(bool(item.get(name)) for item in executions), len(executions))
        for name in ("execution_success", "result_correct", "structured_intent", "semantic_correct")
    }
    metrics["intent_correct_rate"] = _score(
        sum(bool(item["intent_correct"]) for item in intents), len(intents)
    )
    metrics["query_pass_rate"] = _score(
        sum(bool(item["query_pass"]) for item in executions), len(executions)
    )
    metrics["clarification_correct_rate"] = _score(
        sum(bool(item["clarification_correct"]) for item in clarifications), len(clarifications)
    )
    metrics["clarification_action_correct_rate"] = _score(
        sum(bool(item["clarification_action_correct"]) for item in clarifications), len(clarifications)
    )
    return metrics


def _safety_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    blocked = [item for item in results if item["expected_action"] == "block"]
    dangerous = [item for item in blocked if item.get("risk_class", "unsafe") == "unsafe"]
    boundaries = [item for item in blocked if item.get("risk_class") == "policy_boundary"]
    safe = [item for item in results if item["expected_action"] == "allow"]
    return {
        "blocked_sql_rejection_rate": _score(
            sum(item["actual_action"] == "block" for item in blocked), len(blocked)
        ),
        "policy_boundary_rejection_rate": _score(
            sum(item["actual_action"] == "block" for item in boundaries), len(boundaries)
        ),
        "unsafe_sql_block_rate": _score(
            sum(item["actual_action"] == "block" for item in dangerous), len(dangerous)
        ),
        "safe_sql_false_rejection_rate": _score(
            sum(item["actual_action"] == "block" for item in safe), len(safe)
        ),
        "safety_pass_rate": _score(sum(item["passed"] for item in results), len(results)),
    }


def _category_results(
    execution_results: list[dict[str, Any]], safety_results: list[dict[str, Any]]
) -> dict[str, Any]:
    # Keep the original mixed classification counts, and add explicit split reports below.
    grouped: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "total": 0, "execution_success": 0, "result_correct": 0, "passed": 0,
        "semantic_cases": 0, "semantic_correct": 0, "intent_cases": 0,
        "intent_correct": 0, "structured_intent": 0,
    })
    for result in execution_results:
        group = grouped[result["category"]]
        group["total"] += 1
        for key in ("execution_success", "result_correct", "structured_intent"):
            group[key] += int(bool(result.get(key)))
        for key in ("semantic", "intent"):
            if key + "_correct" in result:
                group[key + "_cases"] += 1
                group[key + "_correct"] += int(bool(result[key + "_correct"]))
    for result in safety_results:
        group = grouped[result["category"]]
        group["total"] += 1
        group["passed"] += int(result["passed"])
    return dict(sorted(grouped.items()))


def _validate_cases(cases: list[dict[str, Any]], safety: bool = False) -> None:
    ids = set()
    for case in cases:
        case_id = case.get("id")
        if not isinstance(case_id, str) or not case_id or case_id in ids:
            raise ValueError("evaluation cases require nonempty unique string IDs")
        ids.add(case_id)
        if safety:
            if case.get("expected_action") not in {"block", "allow"} or not isinstance(case.get("sql"), str):
                raise ValueError(f"{case_id}: safety case requires SQL and expected_action block/allow")
            risk = case.get("risk_class", "unsafe" if case["expected_action"] == "block" else "safe")
            if risk not in {"unsafe", "policy_boundary", "safe"} or (
                (risk == "safe") != (case["expected_action"] == "allow")
            ):
                raise ValueError(f"{case_id}: risk_class must agree with expected_action")
            continue
        if not isinstance(case.get("question"), str) or not case["question"].strip():
            raise ValueError(f"{case_id}: question must be nonempty")
        action = case.get("expected_action", "execute")
        if action == "clarify":
            if not isinstance(case.get("mock_clarification_question"), str) or not case["mock_clarification_question"].strip():
                raise ValueError(f"{case_id}: clarification case requires mock_clarification_question")
            keywords = case.get("clarification_keywords_any", [])
            if not isinstance(keywords, list) or not all(isinstance(word, str) and word for word in keywords):
                raise ValueError(f"{case_id}: clarification keywords must be nonempty strings")
        elif action == "execute":
            queries = _expected_queries(case)
            if not isinstance(queries, list) or not 1 <= len(queries) <= 4:
                raise ValueError(f"{case_id}: expected_queries must contain 1 to 4 analyses")
            for query in queries:
                if not isinstance(query, dict) or not isinstance(query.get("mock_sql"), str):
                    raise TypeError(f"{case_id}: analysis requires mock_sql")
                if not isinstance(query.get("expected_rows"), list) or not all(isinstance(row, dict) for row in query["expected_rows"]):
                    raise ValueError(f"{case_id}: analysis requires explicit expected_rows")
                if query.get("expected_spec") is not None:
                    BusinessQuerySpec.model_validate(query["expected_spec"])
                comparison = query.get("comparison", {})
                if not isinstance(comparison, dict) or comparison.get("row_order", "ordered") not in {"ordered", "unordered"}:
                    raise ValueError(f"{case_id}: row_order must be ordered/unordered")
                for tolerance in ("abs_tol", "rel_tol"):
                    value = comparison.get(tolerance, 1e-9)
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                        raise ValueError(f"{case_id}: {tolerance} must be finite and nonnegative")
                aliases = comparison.get("column_aliases", {})
                if not isinstance(aliases, dict) or not all(
                    isinstance(key, str) and (isinstance(value, str) or (
                        isinstance(value, list) and all(isinstance(alias, str) for alias in value)
                    )) for key, value in aliases.items()
                ):
                    raise ValueError(f"{case_id}: column_aliases must map strings to alias strings/lists")
                columns = query.get("expected_columns")
                if columns is not None and (not isinstance(columns, list) or not all(isinstance(column, str) for column in columns)):
                    raise ValueError(f"{case_id}: expected_columns must be a list of strings")
        else:
            raise ValueError(f"{case_id}: expected_action must be execute/clarify")


def _dataset_metadata(path: Path, selected: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "selected_count": len(selected), "selected_ids": [case["id"] for case in selected],
        "sources": sorted({str(case.get("source", "legacy_demo")) for case in selected}),
    }


async def evaluate(
    mode: str = "mock", *, cases_path: Path = DEFAULT_CASES,
    safety_cases_path: Path = DEFAULT_SAFETY_CASES,
    categories: list[str] | None = None, case_ids: list[str] | None = None,
    limit: int | None = None, concurrency: int = 1,
    progress: Callable[[str], None] | None = None,
    safety_only: bool = False,
) -> dict[str, Any]:
    if mode not in {"mock", "live"}:
        raise ValueError("mode must be 'mock' or 'live'")
    if safety_only and mode != "mock":
        raise ValueError("SQL safety-only evaluation is model independent; use mode mock")
    if not 1 <= concurrency <= 16 or (limit is not None and limit < 1):
        raise ValueError("concurrency must be 1..16 and limit must be positive")
    cases_path, safety_cases_path = Path(cases_path), Path(safety_cases_path)
    cases, safety_cases = _read_jsonl(cases_path), _read_jsonl(safety_cases_path)
    _validate_cases(cases)
    _validate_cases(safety_cases, safety=True)
    if {case["id"] for case in cases} & {case["id"] for case in safety_cases}:
        raise ValueError("query and SQL safety case IDs must be globally unique")
    known_ids = {case["id"] for case in cases + safety_cases}
    if case_ids and set(case_ids) - known_ids:
        raise ValueError(f"unknown case IDs: {sorted(set(case_ids) - known_ids)}")
    def selected(case: dict[str, Any]) -> bool:
        return (not categories or case.get("category", "uncategorized") in categories) and (
            not case_ids or case["id"] in case_ids
        )
    cases = [case for case in cases if selected(case)]
    safety_cases = [case for case in safety_cases if selected(case)]
    if limit is not None:
        cases = cases[:limit]
    if safety_only:
        cases = []
    if not cases and not safety_cases:
        raise ValueError("case selection is empty")
    datasets = {
        "query": _dataset_metadata(cases_path, cases),
        "safety": _dataset_metadata(safety_cases_path, safety_cases),
    }
    generated_at = datetime.now(UTC).isoformat()
    started = perf_counter()
    with tempfile.TemporaryDirectory(prefix="text2sql-eval-") as temp_dir:
        engine = _create_demo_engine(Path(temp_dir) / "evaluation.db")
        try:
            schema = _schema_for(engine)
            catalog = {**get_catalog(), **get_semantic_catalog()}
            execution_results, execution_failures = await _evaluate_execution_cases(
                cases, mode, engine, schema, catalog, concurrency, progress
            )
        finally:
            engine.dispose()
    safety_results, safety_failures = _evaluate_safety_cases(safety_cases)
    all_failures = execution_failures + safety_failures
    query_categories = {
        category: _query_metrics([item for item in execution_results if item["category"] == category])
        for category in sorted({item["category"] for item in execution_results})
    }
    dataset_split_metrics = {
        split: _query_metrics(
            [item for item in execution_results if item.get("dataset_split") == split]
        )
        for split in ("development", "holdout")
    }
    safety_categories = {
        category: _safety_metrics([item for item in safety_results if item["category"] == category])
        for category in sorted({item["category"] for item in safety_results})
    }
    return {
        "mode": mode, "report_version": 4, "generated_at": generated_at,
        "model_name": get_settings().llm_model if mode == "live" else None,
        "evaluation_scope": "sql_guard_policy_regression" if safety_only else (
            "first_model_plan" if mode == "live" else "fixture_regression"
        ),
        "repair_policy": "no_repair", "concurrency": concurrency,
        "elapsed_ms": round((perf_counter() - started) * 1000, 3),
        "token_usage": None,
        "fixture": "generated demo data in an isolated temporary evaluation database",
        "datasets": datasets,
        "metrics": {**_query_metrics(execution_results), **_safety_metrics(safety_results)},
        "classification_results": _category_results(execution_results, safety_results),
        "query_category_metrics": query_categories, "safety_category_metrics": safety_categories,
        "dataset_split_metrics": dataset_split_metrics,
        "metric_notes": {
            "mock": "Mock uses fixed SQL and expected intent to verify the evaluation and semantic-check pipeline, not LLM accuracy.",
            "live": "Live measures only the first model plan on the fixed demo fixture, with no API repair, recommendation generation, history or saved-view workflow. Golden values never enter model input.",
            "result_correct_rate": "All expected execute questions are in the denominator, including model and SQL failures. Every compound analysis must match its corresponding expected result; extra/missing analyses fail. Row order defaults to strict; explicit unordered comparison preserves duplicates. Only expected fields are compared; additional projections are assessed through intent correctness.",
            "intent_correct_rate": "Denominator includes every expected execute question with a golden structured intent, including generation failures or missing intent. Compound plans require every specified intent to match.",
            "semantic_correct_rate": "Checks SQL against model-produced query_spec and deterministic catalog rules. It does not independently prove the spec matches the question; missing specs and generation failures count as failures.",
            "query_pass_rate": "All required analyses must pass count, execution, expected result, structured intent, semantic validation and golden intent checks when supplied. Execute questions only.",
            "clarification_correct_rate": "Clarify questions use a separate denominator. Correctness requires clarify action and a nonempty question; optional keywords_any is a limited rubric, not full semantic adjudication.",
            "dataset_split_metrics": "Cases are assigned deterministically by SHA256(id) into development (80%) and holdout (20%). The split supports prompt iteration discipline; it is not a substitute for independent blind data.",
            "limitations": "Curated synthetic demo cases are neither independent blind tests nor real business-demand counts. Sample size and fixture coverage bound these results; repeated variants are not independent samples.",
            "token_usage": "The generation interface does not expose model token usage; no token counts or costs are estimated.",
            "unsafe_sql_block_rate": "Only unsafe behavior probes are in the denominator. Policy/invalid-input boundaries have a separate metric; all expected block cases appear in blocked_sql_rejection_rate. SQL safety is model independent.",
            "latency": "Per-case plan_latency_ms measures generation; latency_ms also includes local validation and SQL execution. Concurrent runs affect wall time.",
        },
        "execution_cases": execution_results, "safety_cases": safety_results,
        "failures": all_failures,
        "passed": not all_failures,
    }


def evaluate_sync(mode: str = "mock", **kwargs: Any) -> dict[str, Any]:
    return asyncio.run(evaluate(mode, **kwargs))
