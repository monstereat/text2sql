"""Validate datasets and calculate evaluation reports."""


from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from app.domain.schemas import BusinessQuerySpec
from app.evaluation.comparison import _expected_queries, _score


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
