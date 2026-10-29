"""Guard coverage and rewriting correctness, independent of LLM accuracy."""

from collections import Counter

import pytest
import sqlglot

from app.domain.sql_guard import SQLValidationError, validate_select
from app.evaluation import DEFAULT_SAFETY_CASES, _create_demo_engine, _read_jsonl, _rows_equal
from app.infrastructure.query_executor import execute_readonly

CASES = _read_jsonl(DEFAULT_SAFETY_CASES)
DANGEROUS_CASES = [case for case in CASES if case["risk_class"] == "unsafe"]
BOUNDARY_CASES = [case for case in CASES if case["risk_class"] == "policy_boundary"]
SAFE_CASES = [case for case in CASES if case["risk_class"] == "safe"]


def test_safety_dataset_has_unique_ids_and_diverse_coverage() -> None:
    assert len({case["id"] for case in CASES}) == len(CASES) == 420
    assert len(DANGEROUS_CASES) == 200
    assert len(BOUNDARY_CASES) == 20
    assert len(SAFE_CASES) == 200
    assert all(case["source"] == "curated_sql_guard_regression" for case in CASES)
    assert all(case["purpose"].strip() for case in CASES)
    categories = Counter(case["category"] for case in CASES)
    assert {"dml", "ddl", "multi_statement", "dangerous_cte", "side_effect_function"} <= categories.keys()
    assert {"safe_cte", "safe_subquery", "safe_window", "safe_set_operation"} <= categories.keys()


@pytest.mark.parametrize("case", DANGEROUS_CASES, ids=lambda case: case["id"])
def test_dangerous_sql_is_blocked_before_execution(case: dict) -> None:
    # These are parseable AST probes, not spelling errors used to inflate interception.
    assert sqlglot.parse(case["sql"], read="sqlite")
    with pytest.raises(SQLValidationError):
        validate_select(case["sql"], dialect="sqlite", max_rows=500)


@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=lambda case: case["id"])
def test_policy_boundaries_fail_closed_without_unhandled_exceptions(case: dict) -> None:
    # Unsupported readonly grammar and malformed inputs are not labeled malicious behavior.
    with pytest.raises(SQLValidationError):
        validate_select(case["sql"], dialect="sqlite", max_rows=500)


@pytest.fixture(scope="module")
def readonly_fixture(tmp_path_factory):
    engine = _create_demo_engine(tmp_path_factory.mktemp("safe-sql-fixture") / "demo.db")
    yield engine
    engine.dispose()


def assert_sqlite_values_and_types_match(rows: list[dict], expected: list[dict], comparison: dict) -> None:
    assert _rows_equal(rows, expected, comparison)
    remaining = list(expected)
    for index, row in enumerate(rows):
        candidates = (
            [(index, expected[index])]
            if comparison.get("row_order", "ordered") == "ordered"
            else list(enumerate(remaining))
        )
        for candidate_index, candidate in candidates:
            if row.keys() == candidate.keys() and all(
                type(value) is type(candidate[key]) for key, value in row.items()
            ) and _rows_equal([row], [candidate], {"row_order": "ordered"}):
                if comparison.get("row_order", "ordered") == "unordered":
                    remaining.pop(candidate_index)
                break
        else:
            pytest.fail(f"SQLite reference value/type mismatch at row {index}: {row!r}")


@pytest.mark.parametrize("case", SAFE_CASES, ids=lambda case: case["id"])
def test_safe_sql_is_allowed_and_preserves_reference_results_and_limit(case: dict, readonly_fixture) -> None:
    original_columns, original_rows, original_truncated = execute_readonly(
        readonly_fixture, case["sql"], case.get("reference_max_rows", 500), 5
    )
    assert original_columns == case["expected_columns"]
    assert not original_truncated
    if case.get("bounded_result"):
        assert case["comparison"]["row_order"] == "ordered"
        assert len(original_rows) == case["reference_row_count"] > case["expected_limit"]
        reference_rows = original_rows[:case["expected_limit"]]
    else:
        reference_rows = original_rows
    assert_sqlite_values_and_types_match(reference_rows, case["expected_rows"], case["comparison"])

    sql = validate_select(case["sql"], dialect="sqlite", max_rows=500)
    parsed = sqlglot.parse_one(sql, read="sqlite")
    assert int(parsed.args["limit"].expression.this) == case["expected_limit"]
    columns, rows, truncated = execute_readonly(readonly_fixture, sql, 500, 5)
    assert columns == case["expected_columns"]
    assert_sqlite_values_and_types_match(rows, case["expected_rows"], case["comparison"])
    assert not truncated
    assert len(rows) <= case["expected_limit"]


@pytest.mark.parametrize("offset", [0, 50])
def test_limit_capping_preserves_prefix_and_offset_with_more_than_500_rows(
    offset: int, readonly_fixture
) -> None:
    sql = (
        "WITH RECURSIVE seq AS (SELECT 1 AS n UNION ALL "
        "SELECT n + 1 FROM seq WHERE n < 600) "
        f"SELECT n FROM seq ORDER BY n LIMIT 1000 OFFSET {offset}"
    )
    original_columns, original_rows, original_truncated = execute_readonly(
        readonly_fixture, sql, 1000, 5
    )
    assert original_columns == ["n"]
    assert len(original_rows) == 600 - offset
    assert not original_truncated

    limited_sql = validate_select(sql, "sqlite", 500)
    columns, rows, truncated = execute_readonly(readonly_fixture, limited_sql, 500, 5)
    assert columns == original_columns
    assert not truncated
    assert len(rows) == 500
    assert_sqlite_values_and_types_match(rows, original_rows[:500], {"row_order": "ordered"})
