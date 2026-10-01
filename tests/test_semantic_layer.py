from app.semantic_layer import get_semantic_catalog, get_semantic_context


def test_semantic_catalog_contains_metric_definitions_and_relationships() -> None:
    catalog = get_semantic_catalog()

    assert any(metric["name"] == "paid_revenue" for metric in catalog["metrics"])
    assert any(
        relationship["from"] == "orders"
        and relationship["to"] == "customers"
        and relationship["join"] == "orders.customer_id = customers.id"
        for relationship in catalog["relationships"]
    )
    assert any(
        dimension["field"] == "customers.city" and dimension["label"] == "城市"
        for dimension in catalog["dimensions"]
    )


def test_semantic_context_includes_metric_rules_and_relationship_join() -> None:
    context = get_semantic_context()

    assert "paid_revenue" in context
    assert "orders.status = 'paid'" in context
    assert "orders -> customers" in context
    assert "orders.customer_id = customers.id" in context
    assert "customers.city: 城市" in context
