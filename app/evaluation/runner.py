"""Execute fixed cases and SQL safety probes."""


from __future__ import annotations

import asyncio
from collections.abc import Callable
from time import perf_counter
from typing import Any

from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.domain.query_registry import get_catalog
from app.domain.schemas import BusinessQuerySpec
from app.domain.semantic_layer import get_semantic_catalog
from app.domain.semantic_validation import infer_time_range_field, validate_sql_semantics
from app.domain.sql_guard import SQLValidationError, validate_select
from app.evaluation.comparison import _expected_queries, _intent_matches, _result_matches_expected
from app.evaluation.fixture import _deterministic_split
from app.infrastructure.query_executor import execute_readonly
from app.workflows.text2sql import PlannedQuery, QueryPlan, Text2SQLError, generate_plan

MAX_ROWS = 500
TIMEOUT_SECONDS = 5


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
