from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app import main, saved_views


def _view_engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'saved-view.db'}")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE sales (id INTEGER PRIMARY KEY, city TEXT, revenue REAL, created_at TEXT)"
        ))
        connection.execute(text(
            "INSERT INTO sales (city, revenue, created_at) VALUES "
            "('Shanghai', 120.5, '2026-09-01 09:00:00'), "
            "('Beijing', 90, '2026-09-30 23:59:59'), "
            "('Shanghai', 205, '2026-10-01 00:00:00'), "
            "('Shenzhen', 70, '2026-08-31 23:59:59')"
        ))
    return engine


def _configure_saved_view_api(monkeypatch, engine, tmp_path):
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(main, "get_schema", lambda: [{
        "name": "sales", "columns": [
            {"name": "id", "type": "INTEGER"},
            {"name": "city", "type": "TEXT"},
            {"name": "revenue", "type": "REAL"},
            {"name": "created_at", "type": "TEXT"},
        ], "relationships": [],
    }])
    monkeypatch.setattr(saved_views, "VIEWS_PATH", tmp_path / "saved_views.json")


def test_saved_view_runs_without_model_and_supports_bound_filters(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(main.app)

    created = client.post("/api/v1/saved-views", json={
        "name": "城市营收", "question": "列出各城市营收",
        "sql": "SELECT id, city, revenue FROM sales ORDER BY id",
        "query_spec": {},
    })

    assert created.status_code == 200
    view = created.json()
    assert view["columns"] == ["id", "city", "revenue"]
    listing = client.get("/api/v1/saved-views")
    assert [item["id"] for item in listing.json()] == [view["id"]]

    def unexpected_model(*_args, **_kwargs):
        raise AssertionError("saved views must not call the model")

    monkeypatch.setattr(main, "generate_plan", unexpected_model)
    run = client.post(f"/api/v1/saved-views/{view['id']}/run", json={
        "filters": [{"field": "city", "operator": "contains", "value": "Shanghai"}],
        "sort_by": "revenue", "sort_direction": "desc", "page": 1, "page_size": 1,
    })

    assert run.status_code == 200, run.text
    assert run.json()["total"] == 2
    assert run.json()["rows"] == [{"id": 3, "city": "Shanghai", "revenue": 205.0}]

    second_page = client.post(f"/api/v1/saved-views/{view['id']}/run", json={
        "filters": [{"field": "revenue", "operator": "gte", "value": "100"}],
        "sort_by": "revenue", "sort_direction": "asc", "page": 2, "page_size": 1,
    })
    assert second_page.status_code == 200, second_page.text
    assert second_page.json()["rows"] == [{"id": 3, "city": "Shanghai", "revenue": 205.0}]
    assert second_page.json()["total"] == 2

    injection = client.post(f"/api/v1/saved-views/{view['id']}/run", json={
        "filters": [{"field": "city", "operator": "equals", "value": "x' OR 1=1 --"}],
    })
    assert injection.status_code == 200
    assert injection.json()["total"] == 0


def test_saved_view_rejects_filter_fields_outside_result(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(main.app)
    created = client.post("/api/v1/saved-views", json={
        "name": "城市", "question": "列出城市",
        "sql": "SELECT city FROM sales", "query_spec": {},
    })
    view_id = created.json()["id"]

    response = client.post(f"/api/v1/saved-views/{view_id}/run", json={
        "filters": [{"field": "id; DROP TABLE sales", "operator": "equals", "value": "1"}],
    })

    assert response.status_code == 422
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM sales")).scalar_one() == 4


def test_saved_view_persists_natural_language_filter_dsl(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)

    parser_calls = []

    async def parsed_filters(description, question, columns, column_kinds):
        parser_calls.append(description)
        assert description == "按城市筛选，按营收区间筛选"
        assert question == "列出各城市营收"
        assert columns == ["city", "revenue"]
        assert column_kinds == {"city": "text", "revenue": "number"}
        return {"filters": [
            {"field": "city", "label": "城市"},
            {"field": "revenue", "label": "营收"},
        ], "unmatched": []}

    monkeypatch.setattr(main, "generate_saved_view_filter_fields", parsed_filters)
    client = TestClient(main.app)
    draft = {
        "question": "列出各城市营收",
        "sql": "SELECT city, revenue FROM sales",
        "query_spec": {},
        "filter_description": "按城市筛选，按营收区间筛选",
    }
    preview = client.post("/api/v1/saved-views/filter-preview", json=draft)
    assert preview.status_code == 200, preview.text
    assert len(preview.json()["filter_dsl"]["filters"]) == 2
    assert client.get("/api/v1/saved-views").json() == []

    created = client.post("/api/v1/saved-views", json={
        **draft,
        "name": "城市营收",
        "filter_dsl": preview.json()["filter_dsl"],
    })

    assert created.status_code == 200, created.text
    assert parser_calls == [draft["filter_description"]]
    view_id = created.json()["id"]
    run = client.post(f"/api/v1/saved-views/{view_id}/run", json={
        "filters": [
            {"field": "city", "operator": "contains", "value": "Shanghai"},
            {"field": "revenue", "operator": "gte", "value": "200"},
        ],
    })
    assert run.status_code == 200, run.text
    assert run.json()["total"] == 1
    assert run.json()["rows"] == [{"city": "Shanghai", "revenue": 205.0}]
    assert run.json()["filter_dsl"] == {
        "version": 1,
        "filters": [
            {"field": "city", "label": "城市", "kind": "text", "operators": ["contains", "equals"]},
            {"field": "revenue", "label": "营收", "kind": "number", "operators": ["equals", "gte", "lte"]},
        ],
        "source_filters": [
            {"field": "sales.created_at", "label": "sales.created_at", "kind": "date", "operators": ["between"]},
        ],
        "sort_fields": ["city", "revenue"],
    }
    rejected = client.post(f"/api/v1/saved-views/{view_id}/run", json={
        "filters": [{"field": "created_at", "operator": "equals", "value": "2026-09-01"}],
    })
    assert rejected.status_code == 422

    tampered_dsl = preview.json()["filter_dsl"]
    tampered_dsl["filters"][0]["operators"] = ["gte"]
    invalid_save = client.post("/api/v1/saved-views", json={
        **draft, "name": "错误 DSL", "filter_dsl": tampered_dsl,
    })
    assert invalid_save.status_code == 422


def test_saved_view_supports_inclusive_date_range(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(main.app)
    created = client.post("/api/v1/saved-views", json={
        "name": "按日期查看销售", "question": "按日期查看销售",
        "sql": "SELECT city, revenue, created_at FROM sales ORDER BY id",
        "query_spec": {},
    })

    assert created.status_code == 200, created.text
    view_id = created.json()["id"]
    run = client.post(f"/api/v1/saved-views/{view_id}/run", json={
        "date_ranges": [{
            "field": "created_at", "start": "2026-09-01", "end": "2026-09-30",
        }],
        "filters": [{"field": "city", "operator": "contains", "value": "Beijing"}],
    })

    assert run.status_code == 200, run.text
    assert run.json()["date_columns"] == ["created_at"]
    assert run.json()["total"] == 1
    assert [row["city"] for row in run.json()["rows"]] == ["Beijing"]

    reversed_range = client.post(f"/api/v1/saved-views/{view_id}/run", json={
        "date_range": {
            "field": "created_at", "start": "2026-09-30", "end": "2026-09-01",
        },
    })
    assert reversed_range.status_code == 422

    invalid = client.post(f"/api/v1/saved-views/{view_id}/run", json={
        "date_range": {
            "field": "city", "start": "2026-09-01", "end": "2026-09-30",
        },
    })
    assert invalid.status_code == 422


def test_saved_view_natural_language_filters_only_the_selected_table(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(main.app)
    created = client.post("/api/v1/saved-views", json={
        "name": "城市销售", "question": "列出城市销售",
        "sql": "SELECT id, city, revenue, created_at FROM sales ORDER BY id",
        "query_spec": {},
    })
    assert created.status_code == 200, created.text
    view_id = created.json()["id"]

    async def parse_request(question, fields):
        assert question == "只看上海，营收不低于 200，创建时间在 10 月 1 日"
        assert {field["field"] for field in fields} == {"id", "city", "revenue", "created_at"}
        return {
            "filters": [
                {"field": "city", "operator": "contains", "value": "Shanghai"},
                {"field": "revenue", "operator": "gte", "value": "200"},
            ],
            "date_ranges": [{
                "field": "created_at", "start": "2026-10-01", "end": "2026-10-01",
            }],
            "search": None,
            "clarification": None,
        }

    monkeypatch.setattr(main, "generate_saved_view_filter_values", parse_request)
    response = client.post(f"/api/v1/saved-views/{view_id}/ask", json={
        "question": "只看上海，营收不低于 200，创建时间在 10 月 1 日",
    })

    assert response.status_code == 200, response.text
    assert response.json()["total"] == 1
    assert response.json()["rows"] == [{
        "id": 3, "city": "Shanghai", "revenue": 205.0,
        "created_at": "2026-10-01 00:00:00",
    }]
    assert response.json()["applied_filters"] == [
        {"field": "city", "operator": "contains", "value": "Shanghai"},
        {"field": "revenue", "operator": "gte", "value": "200"},
    ]


def test_saved_view_natural_language_rejects_fields_outside_configured_dsl(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(main.app)
    created = client.post("/api/v1/saved-views", json={
        "name": "城市", "question": "列出城市",
        "sql": "SELECT city FROM sales", "query_spec": {},
    })
    view_id = created.json()["id"]

    async def parse_request(_question, _fields):
        return {
            "filters": [{"field": "created_at", "operator": "equals", "value": "2026-09-01"}],
            "date_ranges": [], "search": None, "clarification": None,
        }

    monkeypatch.setattr(main, "generate_saved_view_filter_values", parse_request)
    response = client.post(f"/api/v1/saved-views/{view_id}/ask", json={"question": "按创建时间筛选"})

    assert response.status_code == 422
    assert "不属于当前表格可筛范围" in response.json()["detail"]


def test_saved_view_source_date_range_filters_before_aggregation(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(main.app)
    created = client.post("/api/v1/saved-views", json={
        "name": "城市订单数", "question": "各城市订单数",
        "sql": "SELECT city, COUNT(id) AS order_count FROM sales GROUP BY city ORDER BY city",
        "query_spec": {},
    })
    assert created.status_code == 200, created.text
    view_id = created.json()["id"]

    async def parse_request(_question, fields):
        source_date = next(field for field in fields if field["field"] == "sales.created_at")
        assert source_date["scope"] == "source"
        return {
            "filters": [],
            "date_ranges": [{
                "field": "sales.created_at", "start": "2026-09-01", "end": "2026-09-30",
            }],
            "search": None,
            "clarification": None,
        }

    monkeypatch.setattr(main, "generate_saved_view_filter_values", parse_request)
    response = client.post(f"/api/v1/saved-views/{view_id}/ask", json={
        "question": "按创建时间筛选 2026 年 9 月",
    })

    assert response.status_code == 200, response.text
    assert response.json()["columns"] == ["city", "order_count"]
    assert response.json()["date_columns"] == ["sales.created_at"]
    assert response.json()["total"] == 2
    assert {row["city"]: row["order_count"] for row in response.json()["rows"]} == {
        "Shanghai": 1,
        "Beijing": 1,
    }
