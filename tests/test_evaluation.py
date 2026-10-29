from app.domain.schemas import BusinessQuerySpec
from app.evaluation import _intent_matches, _values_equal, evaluate_sync


def test_values_equal_preserves_row_order() -> None:
    actual = [{"id": 1}, {"id": 2}]
    expected = [{"id": 2}, {"id": 1}]

    assert not _values_equal(actual, expected)


def test_values_equal_allows_only_float_precision_noise() -> None:
    assert _values_equal(
        [{"revenue": 635.5000000001}],
        [{"revenue": 635.5}],
    )
    assert not _values_equal(
        [{"revenue": 635.5001}],
        [{"revenue": 635.5}],
    )


def test_intent_match_treats_equivalent_date_boundaries_as_equal() -> None:
    actual = BusinessQuerySpec.model_validate(
        {
            "metrics": ["paid_revenue"],
            "dimensions": ["orders.created_at"],
            "time_range": {
                "field": "orders.created_at",
                "start": "2026-09-01",
                "end": "2026-09-30",
                "end_inclusive": True,
            },
            "order_by": [{"field": "orders.created_at", "direction": "asc"}],
        }
    )
    expected = {
        "metrics": ["paid_revenue"],
        "dimensions": ["orders.created_at"],
        "time_range": {
            "field": "orders.created_at",
            "start": "2026-09-01",
            "end": "2026-10-01",
            "end_inclusive": False,
        },
        "order_by": [{"field": "orders.created_at", "direction": "asc"}],
    }

    assert _intent_matches(actual, expected)


def test_intent_match_still_detects_unrequested_dimensions() -> None:
    actual = BusinessQuerySpec.model_validate(
        {"dimensions": ["orders.id", "orders.amount", "orders.status"]}
    )
    expected = {"dimensions": ["orders.id", "orders.amount"]}

    assert not _intent_matches(actual, expected)


def test_intent_match_resolves_order_alias_to_its_dimension() -> None:
    actual = BusinessQuerySpec.model_validate(
        {
            "metrics": ["paid_revenue"],
            "dimensions": ["orders.created_at"],
            "order_by": [{"field": "day", "direction": "asc"}],
        }
    )
    expected = {
        "metrics": ["paid_revenue"],
        "dimensions": ["orders.created_at"],
        "order_by": [{"field": "orders.created_at", "direction": "asc"}],
    }

    assert _intent_matches(
        actual,
        expected,
        "SELECT DATE(orders.created_at) AS day, SUM(orders.amount) AS paid_revenue "
        "FROM orders GROUP BY DATE(orders.created_at) ORDER BY day ASC",
    )


def test_intent_match_normalizes_metric_defined_filters() -> None:
    actual = BusinessQuerySpec.model_validate(
        {
            "metrics": ["paid_revenue"],
            "filters": [{"field": "orders.status", "operator": "=", "value": "paid"}],
        }
    )

    assert _intent_matches(actual, {"metrics": ["paid_revenue"]})


def test_mock_evaluation_reports_expected_metrics_and_case_counts() -> None:
    from app.evaluation import DEFAULT_CASES, DEFAULT_SAFETY_CASES, _read_jsonl

    queries = _read_jsonl(DEFAULT_CASES)
    safety = _read_jsonl(DEFAULT_SAFETY_CASES)
    executions = [case for case in queries if case.get("expected_action", "execute") == "execute"]
    clarifications = [case for case in queries if case.get("expected_action") == "clarify"]
    dangerous = [case for case in safety if case.get("risk_class", "unsafe") == "unsafe"]
    safe = [case for case in safety if case["expected_action"] == "allow"]
    report = evaluate_sync("mock")

    assert report["mode"] == "mock"
    assert len(report["execution_cases"]) == len(queries)
    assert len(report["safety_cases"]) == len(safety)
    for metric in ("execution_success_rate", "result_correct_rate", "structured_intent_rate",
                   "semantic_correct_rate", "intent_correct_rate", "query_pass_rate"):
        assert report["metrics"][metric] == {
            "numerator": len(executions), "denominator": len(executions), "rate": 1.0,
        }
    assert report["metrics"]["clarification_correct_rate"] == {
        "numerator": len(clarifications), "denominator": len(clarifications),
        "rate": 1.0 if clarifications else None,
    }
    assert "not LLM accuracy" in report["metric_notes"]["mock"]
    assert report["evaluation_scope"] == "fixture_regression"
    assert report["repair_policy"] == "no_repair"
    assert report["model_name"] is None
    assert report["token_usage"] is None
    assert len(report["datasets"]["query"]["sha256"]) == 64
    assert report["metrics"]["unsafe_sql_block_rate"] == {
        "numerator": len(dangerous), "denominator": len(dangerous), "rate": 1.0,
    }
    assert report["metrics"]["safe_sql_false_rejection_rate"] == {
        "numerator": 0, "denominator": len(safe), "rate": 0.0,
    }
    assert report["passed"]
