import asyncio
import json
import subprocess
import sys

import pytest

from app.domain.schemas import BusinessQuerySpec
from app.evaluation import _filter_key, _intent_matches, _result_matches_expected, evaluate_sync
from app.evaluation import runner as evaluation_runner
from app.workflows.text2sql import PlannedQuery, QueryPlan, Text2SQLError


def query_case(case_id="count"):
    return {
        "id": case_id,
        "category": "aggregation",
        "source": "curated_demo",
        "question": "一共有多少位客户？",
        "mock_sql": "SELECT COUNT(*) AS customer_count FROM customers",
        "expected_rows": [{"customer_count": 3}],
        "expected_spec": {"metrics": ["customer_count"]},
    }


def datasets(tmp_path, cases, safety=None):
    query_path = tmp_path / "queries.jsonl"
    safety_path = tmp_path / "safety.jsonl"
    query_path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8"
    )
    safety_path.write_text(
        "".join(json.dumps(case) + "\n" for case in safety or []), encoding="utf-8"
    )
    return {"cases_path": query_path, "safety_cases_path": safety_path}


def test_unordered_comparison_preserves_duplicates_and_tolerance():
    comparison = {"row_order": "unordered", "abs_tol": 0.01, "rel_tol": 0}
    expected = [{"value": 2}, {"value": 1}, {"value": 1}]
    assert _result_matches_expected(
        [{"value": 1.005}, {"value": 2}, {"value": 1}], expected,
        "SELECT value FROM values_table", ["value"], None, comparison,
    )
    assert not _result_matches_expected(
        [{"value": 1}, {"value": 2}, {"value": 2}], expected,
        "SELECT value FROM values_table", ["value"], None, comparison,
    )
    assert not _result_matches_expected(
        [{"value": 1.02}, {"value": 2}, {"value": 1}], expected,
        "SELECT value FROM values_table", ["value"], None, comparison,
    )


def test_alias_comparison_requires_explicit_allowlist_for_metric_alias():
    arguments = ([{"total": 3, "extra": 99}], [{"customer_count": 3}],
                 "SELECT COUNT(*) AS total FROM customers", ["total", "extra"],
                 {"metrics": ["customer_count"]})
    assert not _result_matches_expected(*arguments)
    assert _result_matches_expected(
        *arguments, {"column_aliases": {"customer_count": ["total"]}}
    )


def test_empty_result_still_validates_expected_columns():
    assert _result_matches_expected(
        [], [], "SELECT id FROM customers WHERE 0", ["id"], None,
        expected_columns=["id"],
    )
    assert not _result_matches_expected(
        [], [], "SELECT name FROM customers WHERE 0", ["name"], None,
        expected_columns=["id"],
    )


@pytest.mark.parametrize("sql, rows, columns, expected, dimensions", [
    (
        "SELECT id, amount FROM orders WHERE amount > 205 ORDER BY id",
        [{"id": 3, "amount": 310}], ["id", "amount"],
        [{"order_id": 3, "order_amount": 310}], ["orders.id", "orders.amount"],
    ),
    (
        "SELECT DATE(created_at) AS day FROM orders WHERE id = 3",
        [{"day": "2026-09-03"}], ["day"],
        [{"created_date": "2026-09-03"}], ["orders.created_at"],
    ),
    (
        "SELECT STRFTIME('%Y-%m', created_at) AS month FROM orders WHERE id = 3",
        [{"month": "2026-09"}], ["month"],
        [{"order_month": "2026-09"}], ["orders.created_at"],
    ),
    (
        "SELECT id FROM orders WHERE amount > 9999", [], ["id"], [], ["orders.id"],
    ),
])
def test_single_table_source_fields_and_date_aliases_map_to_golden_dimensions(
    sql, rows, columns, expected, dimensions,
):
    expected_columns = list(expected[0]) if expected else ["order_id"]
    assert _result_matches_expected(
        rows, expected, sql, columns, {"dimensions": dimensions},
        expected_columns=expected_columns,
    )


def test_unqualified_join_projection_is_not_assumed_to_be_one_table():
    assert not _result_matches_expected(
        [{"id": 3}], [{"order_id": 3}],
        "SELECT id FROM orders JOIN customers ON orders.customer_id = customers.id",
        ["id"], {"dimensions": ["orders.id"]},
    )


@pytest.mark.parametrize("metric, aggregate, column", [
    ("paid_revenue", "SUM", "amount"), ("order_count", "COUNT", "id"),
])
def test_aggregate_order_alias_does_not_equal_raw_column_order(metric, aggregate, column):
    expected = {
        "metrics": [metric], "dimensions": ["orders.customer_id"],
        "order_by": [{"field": metric, "direction": "desc"}],
    }
    sql = (
        f"SELECT o.customer_id, {aggregate}(o.{column}) AS {metric} FROM orders o "
        f"GROUP BY o.customer_id ORDER BY {metric} DESC"
    )
    wrong = BusinessQuerySpec.model_validate({
        **expected, "order_by": [{"field": f"orders.{column}", "direction": "desc"}],
    })
    assert not _intent_matches(wrong, expected, sql)
    assert _intent_matches(BusinessQuerySpec.model_validate(expected), expected, sql)


def test_sum_projection_does_not_match_a_raw_dimension():
    assert not _result_matches_expected(
        [{"total": 310}], [{"order_amount": 310}],
        "SELECT SUM(amount) AS total FROM orders WHERE id = 3", ["total"],
        {"dimensions": ["orders.amount"]},
    )


def test_date_order_alias_normalizes_unqualified_single_table_column():
    expected = {
        "dimensions": ["orders.created_at"],
        "order_by": [{"field": "orders.created_at", "direction": "asc"}],
    }
    actual = BusinessQuerySpec.model_validate({
        **expected, "order_by": [{"field": "day", "direction": "asc"}],
    })
    assert _intent_matches(actual, expected, "SELECT DATE(created_at) AS day FROM orders ORDER BY day")


@pytest.mark.parametrize("operator", ["in", "not_in"])
def test_membership_filter_intents_ignore_order_and_duplicates_but_preserve_types(operator):
    expected = {"filters": [{"field": "customers.id", "operator": operator, "value": [1, 3]}]}
    actual = BusinessQuerySpec.model_validate({
        "filters": [{"field": "customers.id", "operator": operator, "value": [3, 1, 3]}],
    })
    assert _intent_matches(actual, expected)
    different_types = BusinessQuerySpec.model_validate({
        "filters": [{"field": "customers.id", "operator": operator, "value": ["3", 1]}],
    })
    assert not _intent_matches(different_types, expected)


@pytest.mark.parametrize("operator", ["=", "between"])
def test_nonmembership_array_values_remain_order_sensitive(operator):
    assert _filter_key({"field": "field", "operator": operator, "value": [1, 3]}) != _filter_key(
        {"field": "field", "operator": operator, "value": [3, 1]}
    )


def test_open_ended_time_range_ignores_unused_end_inclusive_flag():
    expected = {"time_range": {
        "field": "orders.created_at", "start": "2026-09-01", "end": None,
        "end_inclusive": False,
    }}
    actual = BusinessQuerySpec.model_validate({"time_range": {
        **expected["time_range"], "end_inclusive": True,
    }})
    assert _intent_matches(actual, expected)
    actual.time_range.start = "2026-09-02"
    assert not _intent_matches(actual, expected)


def test_bounded_time_range_keeps_end_inclusive_semantics():
    expected = {"time_range": {
        "field": "orders.created_at", "start": "2026-09-01", "end": "2026-09-30",
        "end_inclusive": False,
    }}
    actual = BusinessQuerySpec.model_validate({"time_range": {
        **expected["time_range"], "end_inclusive": True,
    }})
    assert not _intent_matches(actual, expected)


def test_compound_reports_every_analysis_and_no_sql_denominator_for_clarify(tmp_path):
    compound = {
        "id": "compound", "category": "compound", "question": "统计客户数和订单数",
        "expected_queries": [query_case(), {
            "mock_sql": "SELECT COUNT(*) AS order_count FROM orders",
            "expected_rows": [{"order_count": 4}],
            "expected_spec": {"metrics": ["order_count"]},
        }],
    }
    clarify = {
        "id": "ambiguous", "category": "clarification", "question": "看看收入趋势",
        "expected_action": "clarify", "mock_clarification_question": "请明确时间范围",
        "clarification_keywords_any": ["时间"],
    }
    report = evaluate_sync("mock", **datasets(tmp_path, [compound, clarify]))
    assert report["passed"]
    assert len(report["execution_cases"][0]["analyses"]) == 2
    assert report["metrics"]["execution_success_rate"]["denominator"] == 1
    assert report["metrics"]["clarification_correct_rate"]["denominator"] == 1
    assert report["query_category_metrics"]["clarification"]["result_correct_rate"]["rate"] is None


def test_compound_second_result_failure_fails_question(tmp_path):
    first = query_case()
    second = {**query_case(), "expected_rows": [{"customer_count": 999}]}
    compound = {"id": "compound", "question": "执行两项客户数", "expected_queries": [first, second]}
    report = evaluate_sync("mock", **datasets(tmp_path, [compound]))
    result = report["execution_cases"][0]
    assert result["execution_success"]
    assert not result["result_correct"]
    assert result["analyses"][0]["result_correct"]
    assert not result["analyses"][1]["result_correct"]
    assert not report["passed"]


def test_live_errors_and_missing_specs_remain_in_denominators(tmp_path, monkeypatch):
    async def generate_plan(**kwargs):
        if kwargs["question"] == "model fails":
            raise Text2SQLError("model service failed")
        return QueryPlan(action="execute", sql=query_case()["mock_sql"])

    monkeypatch.setattr(evaluation_runner, "generate_plan", generate_plan)
    cases = [query_case("missing-spec"), {**query_case("failed"), "question": "model fails"}]
    report = evaluate_sync("live", **datasets(tmp_path, cases))
    assert report["evaluation_scope"] == "first_model_plan"
    assert report["repair_policy"] == "no_repair"
    assert report["metrics"]["execution_success_rate"] == {
        "numerator": 1, "denominator": 2, "rate": 0.5,
    }
    for metric in ("intent_correct_rate", "semantic_correct_rate", "query_pass_rate"):
        assert report["metrics"][metric] == {"numerator": 0, "denominator": 2, "rate": 0.0}
    assert all("plan_latency_ms" in item for item in report["execution_cases"])
    assert len(report["failures"]) == 2


def test_live_inputs_do_not_contain_golden_sql_spec_or_rows(tmp_path, monkeypatch):
    calls = []

    async def generate_plan(**kwargs):
        calls.append(kwargs)
        return QueryPlan(
            action="execute", sql=query_case()["mock_sql"],
            query_spec=BusinessQuerySpec(metrics=["customer_count"]),
        )

    monkeypatch.setattr(evaluation_runner, "generate_plan", generate_plan)
    case = {**query_case(), "mock_sql": "GOLDEN_MARKER_SQL", "private_marker": "SECRET_GOLD"}
    report = evaluate_sync("live", **datasets(tmp_path, [case]))
    assert report["passed"]
    assert len(calls) == 1
    assert calls[0]["question"] == case["question"]
    serialized = json.dumps(calls)
    assert "GOLDEN_MARKER_SQL" not in serialized
    assert "SECRET_GOLD" not in serialized
    assert "expected_rows" not in serialized
    assert "expected_spec" not in serialized
    assert "repair_context" not in calls[0]


def test_live_extra_analysis_fails_even_when_first_result_is_correct(tmp_path, monkeypatch):
    async def generate_plan(**kwargs):
        query = PlannedQuery(
            question=kwargs["question"], sql=query_case()["mock_sql"],
            query_spec=BusinessQuerySpec(metrics=["customer_count"]),
        )
        return QueryPlan(action="execute", queries=[query, query])

    monkeypatch.setattr(evaluation_runner, "generate_plan", generate_plan)
    report = evaluate_sync("live", **datasets(tmp_path, [query_case()]))
    result = report["execution_cases"][0]
    assert result["analyses"][0]["result_correct"]
    assert not result["analysis_count_correct"]
    assert not result["query_pass"]
    assert not report["passed"]


def test_clarification_action_and_rubric_are_reported_separately(tmp_path, monkeypatch):
    async def generate_plan(**kwargs):
        return QueryPlan(action="clarify", clarification_question="请明确城市")

    monkeypatch.setattr(evaluation_runner, "generate_plan", generate_plan)
    case = {
        "id": "clarify", "question": "最近收入如何", "expected_action": "clarify",
        "mock_clarification_question": "请明确时间范围", "clarification_keywords_any": ["时间"],
    }
    report = evaluate_sync("live", **datasets(tmp_path, [case]))
    assert report["metrics"]["clarification_action_correct_rate"]["rate"] == 1
    assert report["metrics"]["clarification_correct_rate"]["rate"] == 0
    assert report["metrics"]["execution_success_rate"]["denominator"] == 0


def test_selection_metadata_and_bounded_generation(tmp_path, monkeypatch):
    active = 0
    maximum_active = 0
    progress = []

    async def generate_plan(**kwargs):
        nonlocal active, maximum_active
        active += 1
        maximum_active = max(maximum_active, active)
        await asyncio.sleep(0)
        active -= 1
        return QueryPlan(
            action="execute", sql=query_case()["mock_sql"],
            query_spec=BusinessQuerySpec(metrics=["customer_count"]),
        )

    monkeypatch.setattr(evaluation_runner, "generate_plan", generate_plan)
    cases = [query_case(str(index)) for index in range(4)]
    report = evaluate_sync(
        "live", **datasets(tmp_path, cases), categories=["aggregation"], case_ids=["0", "1", "2"],
        limit=2, concurrency=2, progress=progress.append,
    )
    assert maximum_active == 2
    assert [case["id"] for case in report["execution_cases"]] == ["0", "1"]
    assert report["datasets"]["query"]["selected_ids"] == ["0", "1"]
    assert len(progress) == 2


@pytest.mark.parametrize("change", [
    {"expected_rows": None},
    {"comparison": {"row_order": "random"}},
    {"comparison": {"abs_tol": -1}},
    {"comparison": {"column_aliases": []}},
    {"expected_action": "unknown"},
])
def test_malformed_golden_cases_fail_before_generation(tmp_path, change):
    with pytest.raises((TypeError, ValueError)):
        evaluate_sync("mock", **datasets(tmp_path, [{**query_case(), **change}]))


def test_duplicate_ids_and_unknown_case_selection_fail(tmp_path):
    with pytest.raises(ValueError, match="unique"):
        evaluate_sync("mock", **datasets(tmp_path, [query_case(), query_case()]))
    with pytest.raises(ValueError, match="unknown case"):
        evaluate_sync("mock", **datasets(tmp_path, [query_case()]), case_ids=["missing"])


def test_cli_writes_failed_report_and_returns_nonzero(tmp_path):
    paths = datasets(tmp_path, [{**query_case(), "expected_rows": [{"customer_count": 999}]}])
    report_path = tmp_path / "report.json"
    result = subprocess.run([
        sys.executable, "scripts/evaluate.py", "--mode", "mock",
        "--cases", str(paths["cases_path"]), "--safety-cases", str(paths["safety_cases_path"]),
        "--report", str(report_path),
    ], text=True, capture_output=True, check=False)
    assert result.returncode == 1
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert not report["passed"]
    assert json.loads(result.stdout) == report
    assert "count: FAIL" in result.stderr


def test_cli_bad_selection_returns_configuration_error(tmp_path):
    paths = datasets(tmp_path, [query_case()])
    result = subprocess.run([
        sys.executable, "scripts/evaluate.py", "--cases", str(paths["cases_path"]),
        "--safety-cases", str(paths["safety_cases_path"]), "--case-id", "missing",
    ], text=True, capture_output=True, check=False)
    assert result.returncode == 2
    assert "unknown case IDs" in result.stderr
    assert not result.stdout
