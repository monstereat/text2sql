"""Offline Text2SQL evaluation orchestration and public evaluation API."""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from app.config import get_settings
from app.domain.query_registry import get_catalog
from app.domain.semantic_layer import get_semantic_catalog
from app.evaluation.comparison import (
    _dimension_source as _dimension_source,
)
from app.evaluation.comparison import (
    _expected_queries as _expected_queries,
)
from app.evaluation.comparison import (
    _filter_key as _filter_key,
)
from app.evaluation.comparison import (
    _intent_matches as _intent_matches,
)
from app.evaluation.comparison import (
    _metric_filter_keys as _metric_filter_keys,
)
from app.evaluation.comparison import (
    _orders_match as _orders_match,
)
from app.evaluation.comparison import (
    _projection_map as _projection_map,
)
from app.evaluation.comparison import (
    _result_matches_expected as _result_matches_expected,
)
from app.evaluation.comparison import (
    _rows_equal as _rows_equal,
)
from app.evaluation.comparison import (
    _score as _score,
)
from app.evaluation.comparison import (
    _select_alias_sources as _select_alias_sources,
)
from app.evaluation.comparison import (
    _time_ranges_match as _time_ranges_match,
)
from app.evaluation.comparison import (
    _values_equal as _values_equal,
)
from app.evaluation.fixture import (
    _create_demo_engine as _create_demo_engine,
)
from app.evaluation.fixture import (
    _deterministic_split as _deterministic_split,
)
from app.evaluation.fixture import (
    _read_jsonl as _read_jsonl,
)
from app.evaluation.fixture import (
    _schema_for as _schema_for,
)
from app.evaluation.reporting import (
    _category_results as _category_results,
)
from app.evaluation.reporting import (
    _dataset_metadata as _dataset_metadata,
)
from app.evaluation.reporting import (
    _query_metrics as _query_metrics,
)
from app.evaluation.reporting import (
    _safety_metrics as _safety_metrics,
)
from app.evaluation.reporting import (
    _validate_cases as _validate_cases,
)
from app.evaluation.runner import (
    _evaluate_analysis as _evaluate_analysis,
)
from app.evaluation.runner import (
    _evaluate_execution_cases as _evaluate_execution_cases,
)
from app.evaluation.runner import (
    _evaluate_safety_cases as _evaluate_safety_cases,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CASES = PROJECT_ROOT / "evals" / "cases.jsonl"
DEFAULT_SAFETY_CASES = PROJECT_ROOT / "evals" / "safety_cases.jsonl"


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


__all__ = [
    "DEFAULT_CASES",
    "DEFAULT_SAFETY_CASES",
    "PROJECT_ROOT",
    "_category_results",
    "_create_demo_engine",
    "_dataset_metadata",
    "_deterministic_split",
    "_dimension_source",
    "_evaluate_analysis",
    "_evaluate_execution_cases",
    "_evaluate_safety_cases",
    "_expected_queries",
    "_filter_key",
    "_intent_matches",
    "_metric_filter_keys",
    "_orders_match",
    "_projection_map",
    "_query_metrics",
    "_read_jsonl",
    "_result_matches_expected",
    "_rows_equal",
    "_safety_metrics",
    "_schema_for",
    "_score",
    "_select_alias_sources",
    "_time_ranges_match",
    "_validate_cases",
    "_values_equal",
    "evaluate",
    "evaluate_sync",
]
