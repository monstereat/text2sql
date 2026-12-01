import pytest

from app.evaluation import _safety_metrics, _validate_cases, evaluate_sync


def test_policy_rejections_are_not_counted_as_malicious_sql_interception():
    cases = [
        {"expected_action": "block", "actual_action": "block", "risk_class": "unsafe", "passed": True},
        {"expected_action": "block", "actual_action": "block", "risk_class": "policy_boundary", "passed": True},
        {"expected_action": "allow", "actual_action": "allow", "risk_class": "safe", "passed": True},
    ]
    metrics = _safety_metrics(cases)
    assert metrics["unsafe_sql_block_rate"]["denominator"] == 1
    assert metrics["policy_boundary_rejection_rate"]["denominator"] == 1
    assert metrics["blocked_sql_rejection_rate"]["denominator"] == 2
    assert metrics["safe_sql_false_rejection_rate"]["denominator"] == 1


def test_safety_only_does_not_run_generation(monkeypatch):
    async def unexpected_generation(*_args, **_kwargs):
        pytest.fail("SQL guard regression must not call a model")

    monkeypatch.setattr("app.evaluation.runner.generate_plan", unexpected_generation)
    report = evaluate_sync("mock", safety_only=True)
    assert report["execution_cases"] == []
    assert len(report["safety_cases"]) == 420
    assert report["evaluation_scope"] == "sql_guard_policy_regression"
    assert report["model_name"] is None
    assert report["metrics"]["unsafe_sql_block_rate"]["denominator"] == 200
    assert report["metrics"]["policy_boundary_rejection_rate"]["denominator"] == 20
    assert report["metrics"]["safe_sql_false_rejection_rate"]["denominator"] == 200
    assert report["passed"]


def test_safety_only_rejects_misleading_live_mode():
    with pytest.raises(ValueError, match="model independent"):
        evaluate_sync("live", safety_only=True)


def test_invalid_safety_risk_class_cannot_shift_the_denominator():
    with pytest.raises(ValueError, match="risk_class"):
        _validate_cases([{
            "id": "invalid-class", "sql": "DELETE FROM orders",
            "expected_action": "block", "risk_class": "safe",
        }], safety=True)
