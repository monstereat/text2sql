"""Validate curated gold queries against the isolated demo fixture, not an LLM."""

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from app.demo_data import seed_demo_data
from app.domain.query_registry import get_catalog
from app.domain.schemas import BusinessQuerySpec
from app.domain.semantic_layer import get_semantic_catalog
from app.domain.semantic_validation import validate_sql_semantics
from app.domain.sql_guard import validate_select
from app.infrastructure.query_executor import execute_readonly

CASES_PATH = Path(__file__).resolve().parents[1] / "evals" / "cases.jsonl"
CASES = [json.loads(line) for line in CASES_PATH.read_text(encoding="utf-8").splitlines()]
GOLD_QUERIES = [
    (f"{case['id']}:{index + 1}", query)
    for case in CASES
    if case["expected_action"] == "execute"
    for index, query in enumerate(case.get("expected_queries") or [case])
]


@pytest.fixture(scope="module")
def demo_engine(tmp_path_factory):
    engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('query-gold') / 'demo.db'}")
    seed_demo_data(engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def schema(demo_engine):
    inspector = inspect(demo_engine)
    return [
        {"name": table, "columns": inspector.get_columns(table)}
        for table in inspector.get_table_names()
    ]


def test_dataset_has_unique_explicit_scope_and_coverage():
    assert len(CASES) == 208
    assert sum(case["expected_action"] == "execute" for case in CASES) == 200
    assert len({case["id"] for case in CASES}) == len(CASES)
    assert len({case["question"] for case in CASES}) == len(CASES)
    assert all(case["source"] == "curated_demo" for case in CASES)
    categories = Counter(case["category"] for case in CASES)
    assert categories["compound"] == 28
    assert categories["clarification"] + categories["schema_boundary"] == 8
    assert {"join", "time_filter", "time_grain", "ranking", "empty_result", "multi_metric"} <= categories.keys()
    for case in CASES:
        if case["expected_action"] == "clarify":
            assert "mock_sql" not in case
            assert case["clarification_keywords_any"]
            assert any(
                keyword in case["mock_clarification_question"]
                for keyword in case["clarification_keywords_any"]
            )
        elif case.get("expected_queries"):
            assert 2 <= len(case["expected_queries"]) <= 4


def test_original_100_question_baseline_is_preserved():
    baseline = "\n".join(CASES_PATH.read_text(encoding="utf-8").splitlines()[:100]) + "\n"
    assert hashlib.sha256(baseline.encode()).hexdigest() == (
        "c5fa0a11a0bf4d4d7d16a178bd4cf5ff1ad4c5873d01dce5611558d9c7fbf61e"
    )


@pytest.mark.parametrize("case_id,query", GOLD_QUERIES, ids=[row[0] for row in GOLD_QUERIES])
def test_gold_sql_returns_hand_reviewed_fixture_rows(case_id, query, demo_engine, schema):
    safe_sql = validate_select(query["mock_sql"], dialect="sqlite", max_rows=500)
    columns, rows, truncated = execute_readonly(
        demo_engine, safe_sql, max_rows=500, timeout_seconds=5
    )
    assert not truncated, case_id
    assert columns == query["expected_columns"], case_id
    assert rows == query["expected_rows"], case_id
    checks = validate_sql_semantics(
        query["mock_sql"],
        BusinessQuerySpec.model_validate(query["expected_spec"]),
        "sqlite",
        schema,
        {**get_catalog(), **get_semantic_catalog()},
    )
    assert all(check.passed for check in checks), [
        check.model_dump() for check in checks if not check.passed
    ]


def test_schema_boundary_cases_match_real_demo_schema(schema):
    columns = {table["name"]: {column["name"] for column in table["columns"]} for table in schema}
    assert "created_at" in columns["orders"]
    assert "created_at" in columns["customers"]
    assert "updated_at" not in columns["orders"]
    assert set(columns) == {"orders", "customers"}
