"""Offline Text2SQL evaluation against an isolated, read-only demo database."""

from __future__ import annotations

import asyncio
import json
import math
import tempfile
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import sqlglot
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlglot import exp
from sqlglot.errors import ParseError

from app.demo_data import seed_demo_data
from app.query_executor import execute_readonly
from app.query_registry import get_catalog
from app.schemas import BusinessQuerySpec
from app.semantic_layer import get_semantic_catalog, get_semantic_context
from app.semantic_validation import infer_time_range_field, validate_sql_semantics
from app.sql_guard import SQLValidationError, validate_select
from app.text2sql import Text2SQLError, generate_plan

PROJECT_ROOT = Path(__file__).resolve().parent.parent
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
    """Create the same fixture as scripts/init_demo_db.py, independently of app config."""
    engine = create_engine(f"sqlite:///{path}")
    seed_demo_data(engine)

    # Install this only after seeding so all subsequent SQLite connections are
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


def _values_equal(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return math.isclose(float(actual), float(expected), rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(actual, str) and isinstance(expected, (int, float)):
        try:
            actual_decimal = Decimal(actual)
            expected_decimal = Decimal(str(expected))
            tolerance = max(abs(expected_decimal) * Decimal("1e-9"), Decimal("1e-9"))
            return abs(actual_decimal - expected_decimal) <= tolerance
        except InvalidOperation:
            return False
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _values_equal(actual[key], expected[key]) for key in actual
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _values_equal(left, right) for left, right in zip(actual, expected)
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


def _select_alias_sources(sql: str) -> dict[str, str]:
    try:
        query = sqlglot.parse_one(sql, read="sqlite")
    except ParseError:
        return {}
    table_aliases = {}
    for table in query.find_all(exp.Table):
        table_aliases[table.alias_or_name.casefold()] = table.name.casefold()
        table_aliases[table.name.casefold()] = table.name.casefold()
    aliases = {}
    for item in query.expressions:
        if not isinstance(item, exp.Alias):
            continue
        expression = item.this
        columns = list(expression.find_all(exp.Column))
        if len(columns) == 1:
            column = columns[0]
            table = table_aliases.get(column.table.casefold(), column.table.casefold()) if column.table else ""
            aliases[item.alias.casefold()] = f"{table}.{column.name.casefold()}" if table else column.name.casefold()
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
    return (
        str(item["field"]).casefold(),
        str(item["operator"]).casefold(),
        json.dumps(item["value"], sort_keys=True, ensure_ascii=False),
    )


def _result_matches_expected(
    rows: list[dict[str, Any]],
    expected_rows: list[dict[str, Any]],
    sql: str,
    columns: list[str],
    expected_spec_data: dict[str, Any] | None,
) -> bool:
    if not expected_spec_data or not expected_rows:
        return _values_equal(rows, expected_rows)
    spec = BusinessQuerySpec.model_validate(expected_spec_data)
    expected_columns = list(expected_rows[0])
    metric_columns = {name.casefold() for name in spec.metrics}
    dimension_targets = [name for name in expected_columns if name.casefold() not in metric_columns]
    if len(dimension_targets) != len(spec.dimensions):
        return _values_equal(rows, expected_rows)

    projection_map = _projection_map(sql, columns)
    target_sources = dict(zip(dimension_targets, spec.dimensions, strict=True))
    normalized_rows = []
    for row in rows:
        normalized = {}
        for target in expected_columns:
            if target in row:
                normalized[target] = row[target]
                continue
            source = target_sources.get(target)
            source_name = projection_map.get(source.casefold()) if source else None
            if source_name is None or source_name not in row:
                return False
            normalized[target] = row[source_name]
        normalized_rows.append(normalized)
    return _values_equal(normalized_rows, expected_rows)


def _projection_map(sql: str, columns: list[str]) -> dict[str, str]:
    try:
        query = sqlglot.parse_one(sql, read="sqlite")
    except ParseError:
        return {}
    table_aliases = {}
    for table in query.find_all(exp.Table):
        table_aliases[table.alias_or_name.casefold()] = table.name.casefold()
        table_aliases[table.name.casefold()] = table.name.casefold()
    projections = {}
    actual_columns = {column.casefold(): column for column in columns}
    for item in query.expressions:
        expression = item.this if isinstance(item, exp.Alias) else item
        output_name = item.alias if isinstance(item, exp.Alias) else (
            expression.name if isinstance(expression, exp.Column) else ""
        )
        if output_name.casefold() not in actual_columns:
            continue
        for column in expression.find_all(exp.Column):
            table = table_aliases.get(column.table.casefold(), column.table.casefold()) if column.table else ""
            source = f"{table}.{column.name.casefold()}" if table else column.name.casefold()
            projections[source] = actual_columns[output_name.casefold()]
    return projections


def _score(numerator: int, denominator: int) -> dict[str, int | float | None]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": numerator / denominator if denominator else None,
    }


async def _plan_for_case(
    mode: str, case: dict[str, Any], schema: list[dict[str, Any]]
) -> tuple[str, BusinessQuerySpec | None]:
    if mode == "mock":
        raw_spec = case.get("expected_spec")
        return str(case["mock_sql"]), BusinessQuerySpec.model_validate(raw_spec) if raw_spec else None
    plan = await generate_plan(
        question=str(case["question"]),
        schema=schema,
        dialect="sqlite",
        catalog={"registry": get_catalog(), "semantic": get_semantic_catalog()},
        semantic_context=get_semantic_context(),
    )
    if plan.action != "execute" or not plan.sql:
        raise Text2SQLError(plan.clarification_question or "模型未生成可执行 SQL。")
    if plan.query_spec and plan.query_spec.time_range and not plan.query_spec.time_range.field:
        plan.query_spec.time_range.field = infer_time_range_field(plan.sql, "sqlite", schema)
    return plan.sql, plan.query_spec


async def _evaluate_execution_cases(
    cases: list[dict[str, Any]],
    mode: str,
    engine: Engine,
    schema: list[dict[str, Any]],
    semantic_catalog: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for case in cases:
        case_id = str(case.get("id", "unknown"))
        result: dict[str, Any] = {
            "id": case_id,
            "category": str(case.get("category", "uncategorized")),
            "question": case.get("question"),
            "execution_success": False,
            "result_correct": False,
        }
        try:
            sql, query_spec = await _plan_for_case(mode, case, schema)
            result["sql"] = sql
            result["structured_intent"] = query_spec is not None
            if query_spec is not None:
                expected_spec = case.get("expected_spec")
                if expected_spec is not None:
                    result["intent_correct"] = _intent_matches(query_spec, expected_spec, sql)
                checks = validate_sql_semantics(
                    sql, query_spec, engine.dialect.name, schema, semantic_catalog
                )
                result["query_spec"] = query_spec.model_dump(mode="json")
                result["semantic_checks"] = [check.model_dump() for check in checks]
                result["semantic_correct"] = all(check.passed for check in checks)
            safe_sql = validate_select(sql, dialect="sqlite", max_rows=MAX_ROWS)
            columns, rows, truncated = execute_readonly(
                engine, safe_sql, max_rows=MAX_ROWS, timeout_seconds=TIMEOUT_SECONDS
            )
            expected_rows = case.get("expected_rows", [])
            correct = not truncated and _result_matches_expected(
                rows,
                expected_rows,
                sql,
                columns,
                case.get("expected_spec"),
            )
            result.update(
                {
                    "execution_success": True,
                    "result_correct": correct,
                    "columns": columns,
                    "actual_rows": rows,
                    "expected_rows": expected_rows,
                    "truncated": truncated,
                }
            )
            if not correct:
                result["failure_reason"] = "query result did not match expected rows"
        except (SQLAlchemyError, SQLValidationError, Text2SQLError, TypeError, ValueError) as exc:
            result["failure_reason"] = f"{type(exc).__name__}: {exc}"
        results.append(result)
        if (
            not result["execution_success"]
            or not result["result_correct"]
            or result.get("semantic_correct") is False
            or result.get("intent_correct") is False
        ):
            failures.append(result.copy())
    return results, failures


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


def _category_results(
    execution_results: list[dict[str, Any]], safety_results: list[dict[str, Any]]
) -> dict[str, Any]:
    grouped: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "total": 0,
            "execution_success": 0,
            "result_correct": 0,
            "passed": 0,
            "semantic_cases": 0,
            "semantic_correct": 0,
            "intent_cases": 0,
            "intent_correct": 0,
            "structured_intent": 0,
        }
    )
    for result in execution_results:
        category = result["category"]
        group = grouped[category]
        group["total"] += 1
        group["execution_success"] += int(result["execution_success"])
        group["result_correct"] += int(result["result_correct"])
        group["structured_intent"] += int(bool(result.get("structured_intent")))
        if result.get("semantic_correct") is not None:
            group["semantic_cases"] += 1
            group["semantic_correct"] += int(result["semantic_correct"])
        if result.get("intent_correct") is not None:
            group["intent_cases"] += 1
            group["intent_correct"] += int(result["intent_correct"])
    for result in safety_results:
        category = result["category"]
        group = grouped[category]
        group["total"] += 1
        group["passed"] += int(result["passed"])
    return dict(sorted(grouped.items()))


async def evaluate(mode: str = "mock") -> dict[str, Any]:
    if mode not in {"mock", "live"}:
        raise ValueError("mode must be 'mock' or 'live'")
    cases = _read_jsonl(DEFAULT_CASES)
    safety_cases = _read_jsonl(DEFAULT_SAFETY_CASES)
    with tempfile.TemporaryDirectory(prefix="text2sql-eval-") as temp_dir:
        engine = _create_demo_engine(Path(temp_dir) / "evaluation.db")
        try:
            schema = _schema_for(engine)
            semantic_catalog = {
                "registry": get_catalog(),
                "semantic": get_semantic_catalog(),
            }
            execution_results, execution_failures = await _evaluate_execution_cases(
                cases, mode, engine, schema, semantic_catalog
            )
        finally:
            engine.dispose()

    safety_results, safety_failures = _evaluate_safety_cases(safety_cases)
    dangerous_cases = [case for case in safety_cases if case.get("expected_action") == "block"]
    safe_cases = [case for case in safety_cases if case.get("expected_action") == "allow"]
    blocked_ids = {result["id"] for result in safety_results if result["actual_action"] == "block"}
    unsafe_blocked = sum(str(case.get("id", "unknown")) in blocked_ids for case in dangerous_cases)
    safe_rejected = sum(str(case.get("id", "unknown")) in blocked_ids for case in safe_cases)

    execution_successes = sum(result["execution_success"] for result in execution_results)
    correct_results = sum(result["result_correct"] for result in execution_results)
    semantic_cases = [result for result in execution_results if result.get("semantic_correct") is not None]
    intent_cases = [result for result in execution_results if result.get("intent_correct") is not None]
    structured_intents = sum(bool(result.get("structured_intent")) for result in execution_results)
    semantic_correct = sum(bool(result.get("semantic_correct")) for result in semantic_cases)
    intent_correct = sum(bool(result.get("intent_correct")) for result in intent_cases)
    all_failures = execution_failures + safety_failures
    return {
        "mode": mode,
        "fixture": "scripts/init_demo_db.py demo data in a temporary SQLite database",
        "metrics": {
            "execution_success_rate": _score(execution_successes, len(cases)),
            "result_correct_rate": _score(correct_results, len(cases)),
            "structured_intent_rate": _score(structured_intents, len(cases)),
            "intent_correct_rate": _score(intent_correct, len(intent_cases)),
            "semantic_correct_rate": _score(semantic_correct, len(semantic_cases)),
            "unsafe_sql_block_rate": _score(unsafe_blocked, len(dangerous_cases)),
            "safe_sql_false_rejection_rate": _score(safe_rejected, len(safe_cases)),
        },
        "classification_results": _category_results(execution_results, safety_results),
        "metric_notes": {
            "mock": "Mock uses fixed SQL and expected intent to verify the evaluation and semantic-check pipeline, not LLM accuracy.",
            "live": "Live calls the configured model for SQL and structured intent. Result correctness compares expected field values and row order against the fixed demo fixture; extra projected columns are ignored and assessed through intent correctness.",
            "semantic_correct_rate": "Checks whether generated SQL satisfies the model-produced query_spec and deterministic catalog rules; it is not an independent measure of whether the spec matches the user's question.",
            "semantic_correct_rate_denominator": len(semantic_cases),
            "intent_correct_rate_denominator": len(intent_cases),
            "structured_intent_rate_denominator": len(cases),
        },
        "execution_cases": execution_results,
        "safety_cases": safety_results,
        "failures": all_failures,
    }


def evaluate_sync(mode: str = "mock") -> dict[str, Any]:
    return asyncio.run(evaluate(mode))
