from sqlalchemy import create_engine

from app.demo_data import seed_demo_data
from app.domain.query_registry import get_catalog
from app.domain.schemas import BusinessQuerySpec, QueryFilter, QuerySort, QueryTimeRange
from app.domain.semantic_layer import get_semantic_catalog
from app.domain.semantic_validation import (
    infer_time_range_field,
    validate_result_shape,
    validate_sql_semantics,
)
from app.evaluation.fixture import _schema_for


def _catalog() -> dict:
    return {**get_catalog(), **get_semantic_catalog()}


def _demo_schema():
    engine = create_engine("sqlite://")
    seed_demo_data(engine)
    schema = _schema_for(engine)
    engine.dispose()
    return schema


def _checks(sql: str, spec: BusinessQuerySpec):
    return validate_sql_semantics(sql, spec, "sqlite", _demo_schema(), _catalog())


def test_semantic_validation_accepts_catalog_metric_and_required_filter() -> None:
    checks = _checks(
        "SELECT SUM(amount) AS paid_revenue FROM orders WHERE status = 'paid'",
        BusinessQuerySpec(metrics=["paid_revenue"]),
    )

    assert checks
    assert all(check.passed for check in checks)


def test_semantic_validation_rejects_wrong_metric_expression() -> None:
    checks = _checks(
        "SELECT COUNT(*) AS paid_revenue FROM orders WHERE status = 'paid'",
        BusinessQuerySpec(metrics=["paid_revenue"]),
    )

    assert any(check.name == "metric:paid_revenue" and not check.passed for check in checks)


def test_semantic_validation_rejects_missing_required_metric_filter() -> None:
    checks = _checks(
        "SELECT SUM(amount) AS paid_revenue FROM orders",
        BusinessQuerySpec(metrics=["paid_revenue"]),
    )

    assert any(check.name == "metric_filter:paid_revenue" and not check.passed for check in checks)


def test_semantic_validation_checks_dimension_relationship_time_and_sort() -> None:
    sql = (
        "SELECT c.city, SUM(o.amount) AS paid_revenue FROM customers c "
        "JOIN orders o ON o.customer_id = c.id WHERE o.status = 'paid' "
        "AND o.created_at >= '2026-09-01' AND o.created_at < '2026-10-01' "
        "GROUP BY c.city ORDER BY paid_revenue DESC LIMIT 20"
    )
    spec = BusinessQuerySpec(
        metrics=["paid_revenue"],
        dimensions=["customers.city"],
        time_range=QueryTimeRange(
            field="orders.created_at", start="2026-09-01", end="2026-10-01"
        ),
        filters=[QueryFilter(field="orders.status", operator="=", value="paid")],
        order_by=[QuerySort(field="paid_revenue", direction="desc")],
        limit=20,
    )

    checks = _checks(sql, spec)

    assert checks
    assert all(check.passed for check in checks), checks


def test_semantic_validation_rejects_missing_dimension_group_and_join() -> None:
    sql = "SELECT c.city, SUM(o.amount) AS paid_revenue FROM customers c, orders o GROUP BY c.id"
    spec = BusinessQuerySpec(metrics=["paid_revenue"], dimensions=["customers.city"])

    checks = _checks(sql, spec)

    assert any(check.name == "dimension:customers.city" and not check.passed for check in checks)
    assert any(check.name == "relationship:orders:customers" and not check.passed for check in checks)


def test_result_shape_checks_planned_columns() -> None:
    spec = BusinessQuerySpec(metrics=["paid_revenue"], dimensions=["customers.city"])

    checks = validate_result_shape(spec, ["paid_revenue", "city"])

    assert len(checks) == 2
    assert all(check.passed for check in checks)


def test_query_spec_normalizes_string_filter_and_sort_fields() -> None:
    spec = BusinessQuerySpec.model_validate(
        {"filters": ["orders.amount >= 200"], "order_by": ["orders.amount DESC"]}
    )

    assert spec.filters[0].field == "orders.amount"
    assert spec.filters[0].operator == ">="
    assert spec.filters[0].value == 200
    assert spec.order_by[0].direction == "desc"


def test_semantic_validation_accepts_not_in_filter() -> None:
    checks = _checks(
        "SELECT name FROM customers WHERE city NOT IN ('Shanghai')",
        BusinessQuerySpec(
            filters=[QueryFilter(field="customers.city", operator="not_in", value=["Shanghai"])]
        ),
    )

    assert any(check.name == "filter:customers.city" and check.passed for check in checks)


def test_infers_missing_time_field_only_from_unambiguous_date_predicate() -> None:
    field = infer_time_range_field(
        "SELECT SUM(amount) AS paid_revenue FROM orders WHERE created_at >= '2026-09-01' "
        "AND created_at < '2026-10-01'",
        "sqlite",
        [{"name": "orders", "columns": [{"name": "created_at", "type": "TEXT"}]}],
    )

    assert field == "orders.created_at"
