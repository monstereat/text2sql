"""Regression cases for semantic checks that must reject invalid query plans."""

from app.schemas import BusinessQuerySpec
from app.semantic_validation import validate_sql_semantics

SCHEMA = [
    {
        "name": "orders",
        "columns": [
            {"name": "id", "type": "integer", "primary_key": True, "nullable": False},
            {"name": "amount", "type": "real"},
            {"name": "status", "type": "text"},
            {"name": "city", "type": "text"},
        ],
    },
    {
        "name": "customers",
        "columns": [
            {"name": "id", "type": "integer", "primary_key": True, "nullable": False},
            {"name": "city", "type": "text"},
        ],
    },
]


def _checks(sql: str, spec: BusinessQuerySpec, *, metrics: list[dict] | None = None) -> dict[str, bool]:
    checks = validate_sql_semantics(
        sql,
        spec,
        "sqlite",
        SCHEMA,
        {
            "semantic": {
                "metrics": metrics or [],
                "relationships": [],
            },
            "registry": {},
        },
    )
    return {check.name: check.passed for check in checks}


def test_required_metric_filter_cannot_be_bypassed_by_or() -> None:
    checks = _checks(
        "SELECT SUM(o.amount) AS paid_revenue FROM orders o "
        "WHERE o.status = 'paid' OR 1 = 1",
        BusinessQuerySpec(metrics=["paid_revenue"]),
        metrics=[
            {
                "name": "paid_revenue",
                "expression": "SUM(orders.amount)",
                "filters": "orders.status = 'paid'",
                "tables": ["orders"],
            }
        ],
    )

    assert checks["metric:paid_revenue"]
    assert not checks["metric_filter:paid_revenue"]


def test_qualified_dimension_must_come_from_the_requested_table() -> None:
    checks = _checks(
        "SELECT o.city, COUNT(*) AS row_count FROM orders o "
        "JOIN customers c ON 1 = 1 GROUP BY o.city",
        BusinessQuerySpec(dimensions=["customers.city"]),
    )

    assert not checks["dimension:customers.city"]


def test_count_star_does_not_satisfy_distinct_dimension_metric() -> None:
    checks = _checks(
        "SELECT COUNT(*) AS city_count FROM customers",
        BusinessQuerySpec(metrics=["city_count"]),
        metrics=[
            {
                "name": "city_count",
                "expression": "COUNT(DISTINCT customers.city)",
                "tables": ["customers"],
            }
        ],
    )

    assert not checks["metric:city_count"]


def test_left_join_on_does_not_satisfy_required_metric_filter() -> None:
    checks = _checks(
        "SELECT SUM(o.amount) AS paid_revenue FROM orders o "
        "LEFT JOIN customers c ON o.status = 'paid'",
        BusinessQuerySpec(metrics=["paid_revenue"]),
        metrics=[
            {
                "name": "paid_revenue",
                "expression": "SUM(orders.amount)",
                "filters": "orders.status = 'paid'",
                "tables": ["orders"],
            }
        ],
    )

    assert not checks["metric_filter:paid_revenue"]


def test_metric_expression_rejects_scaled_sum_with_offset() -> None:
    checks = _checks(
        "SELECT SUM(o.amount * 2) + 100 AS paid_revenue FROM orders o "
        "WHERE o.status = 'paid'",
        BusinessQuerySpec(metrics=["paid_revenue"]),
        metrics=[
            {
                "name": "paid_revenue",
                "expression": "SUM(orders.amount)",
                "filters": "orders.status = 'paid'",
                "tables": ["orders"],
            }
        ],
    )

    assert not checks["metric:paid_revenue"]


def test_case_wrapped_constant_predicate_does_not_satisfy_metric_filter() -> None:
    checks = _checks(
        "SELECT SUM(o.amount) AS paid_revenue FROM orders o "
        "WHERE CASE WHEN o.status = 'paid' THEN 1 ELSE 1 END = 1",
        BusinessQuerySpec(metrics=["paid_revenue"]),
        metrics=[
            {
                "name": "paid_revenue",
                "expression": "SUM(orders.amount)",
                "filters": "orders.status = 'paid'",
                "tables": ["orders"],
            }
        ],
    )

    assert not checks["metric_filter:paid_revenue"]


def test_compound_required_metric_filter_checks_every_condition() -> None:
    checks = _checks(
        "SELECT SUM(o.amount) AS paid_revenue FROM orders o "
        "WHERE o.status = 'paid'",
        BusinessQuerySpec(metrics=["paid_revenue"]),
        metrics=[
            {
                "name": "paid_revenue",
                "expression": "SUM(orders.amount)",
                "filters": "orders.status = 'paid' AND orders.amount >= 100",
                "tables": ["orders"],
            }
        ],
    )

    assert not checks["metric_filter:paid_revenue"]


def test_date_equality_satisfies_an_inclusive_single_day_range() -> None:
    checks = validate_sql_semantics(
        "SELECT SUM(orders.amount) AS paid_revenue FROM orders "
        "WHERE orders.status = 'paid' AND DATE(orders.created_at) = '2026-09-09'",
        BusinessQuerySpec(
            metrics=["paid_revenue"],
            time_range={
                "field": "orders.created_at",
                "start": "2026-09-09",
                "end": "2026-09-09",
                "end_inclusive": True,
            },
        ),
        "sqlite",
        SCHEMA,
        {
            "semantic": {
                "metrics": [
                    {
                        "name": "paid_revenue",
                        "expression": "SUM(orders.amount)",
                        "filters": "orders.status = 'paid'",
                        "tables": ["orders"],
                    }
                ],
                "relationships": [],
            },
            "registry": {},
        },
    )

    assert any(check.name == "time_range" and check.passed for check in checks)


def test_date_equality_does_not_satisfy_a_one_sided_time_range() -> None:
    checks = _checks(
        "SELECT SUM(orders.amount) AS paid_revenue FROM orders "
        "WHERE orders.status = 'paid' AND DATE(orders.created_at) = '2026-09-09'",
        BusinessQuerySpec(
            metrics=["paid_revenue"],
            time_range={"field": "orders.created_at", "start": "2026-09-09"},
        ),
    )

    assert not checks["time_range"]


def test_like_pattern_must_match_the_requested_pattern() -> None:
    checks = _checks(
        "SELECT id FROM orders WHERE status LIKE '%foo%'",
        BusinessQuerySpec(
            filters=[{"field": "orders.status", "operator": "like", "value": "foo"}]
        ),
    )

    assert not checks["filter:orders.status"]


def test_count_star_does_not_replace_nullable_counted_column() -> None:
    checks = _checks(
        "SELECT COUNT(*) AS amount_count FROM orders",
        BusinessQuerySpec(metrics=["amount_count"]),
        metrics=[
            {
                "name": "amount_count",
                "expression": "COUNT(orders.amount)",
                "tables": ["orders"],
            }
        ],
    )

    assert not checks["metric:amount_count"]


def test_count_star_does_not_replace_counted_column_from_left_join_side() -> None:
    checks = _checks(
        "SELECT COUNT(*) AS order_count FROM customers c "
        "LEFT JOIN (SELECT id FROM orders) o ON o.id = c.id",
        BusinessQuerySpec(metrics=["order_count"]),
        metrics=[
            {
                "name": "order_count",
                "expression": "COUNT(orders.id)",
                "tables": ["orders"],
            }
        ],
    )

    assert not checks["metric:order_count"]


def test_exists_subquery_join_cannot_satisfy_main_query_relationship() -> None:
    checks = validate_sql_semantics(
        "SELECT c.city, SUM(o.amount) AS paid_revenue FROM orders o "
        "JOIN customers c ON 1 = 1 "
        "WHERE o.status = 'paid' AND EXISTS ("
        "SELECT 1 FROM orders o2 JOIN customers c2 ON o2.id = c2.id"
        ") GROUP BY c.city",
        BusinessQuerySpec(
            metrics=["paid_revenue"],
            dimensions=["customers.city"],
        ),
        "sqlite",
        SCHEMA,
        {
            "semantic": {
                "metrics": [
                    {
                        "name": "paid_revenue",
                        "expression": "SUM(orders.amount)",
                        "filters": "orders.status = 'paid'",
                        "tables": ["orders"],
                    }
                ],
                "relationships": [
                    {
                        "from": "orders",
                        "to": "customers",
                        "join": "orders.id = customers.id",
                    }
                ],
            },
            "registry": {},
        },
    )

    relationship_check = next(
        check for check in checks if check.name == "relationship:orders:customers"
    )
    assert not relationship_check.passed
