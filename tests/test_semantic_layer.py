from app.domain.semantic_layer import get_semantic_catalog


def test_metric_catalog_contains_only_business_metric_definitions() -> None:
    catalog = get_semantic_catalog()

    assert set(catalog) == {"metrics"}
    assert any(metric["name"] == "paid_revenue" for metric in catalog["metrics"])
