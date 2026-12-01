import json
import sqlite3

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.api.main import app
from app.api.routes import saved_view_filters as filter_routes
from app.api.routes import saved_view_query as query_routes
from app.api.routes import saved_views as main
from app.infrastructure import saved_views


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
    schema = [{
        "name": "sales", "columns": [
            {"name": "id", "type": "INTEGER"},
            {"name": "city", "type": "TEXT"},
            {"name": "revenue", "type": "REAL"},
            {"name": "created_at", "type": "TEXT"},
        ], "relationships": [],
    }]
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(main, "get_schema", lambda: schema)
    monkeypatch.setattr(query_routes, "get_schema", lambda: schema)
    monkeypatch.setattr(saved_views, "VIEWS_PATH", tmp_path / "saved_views.json")

    async def generated_insights(**kwargs):
        if not kwargs["rows"]:
            return main.BusinessInsights(status="insufficient_data", summary="查询没有返回数据。")
        return main.BusinessInsights(status="available", summary="基于测试结果生成。")

    monkeypatch.setattr(main, "generate_business_insights", generated_insights)
    return schema


def test_saved_view_runs_without_model_and_supports_bound_filters(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(app)

    async def unexpected_insights(**_kwargs):
        raise AssertionError("saved views without an advice request must use only the saved query and DSL")

    monkeypatch.setattr(main, "generate_business_insights", unexpected_insights)

    created = client.post("/api/v1/saved-views", json={
        "name": "城市营收", "question": "列出各城市营收",
        "sql": "SELECT id, city, revenue FROM sales ORDER BY id",
        "query_spec": {},
    })

    assert created.status_code == 200
    view = created.json()
    assert view["columns"] == ["id", "city", "revenue"]
    assert view["page_dsl"]["version"] == 2
    assert [node["componentName"] for node in view["page_dsl"]["page"]["children"]] == [
        "Header", "FilterPanel", "Table", "Pagination", "InsightsPanel",
    ]
    listing = client.get("/api/v1/saved-views")
    assert [item["id"] for item in listing.json()] == [view["id"]]
    assert listing.json()[0]["insights_requested"] is False
    assert listing.json()[0]["page_dsl"]["version"] == 2

    def unexpected_semantic_validation(*_args, **_kwargs):
        raise AssertionError("saved views should not repeat semantic validation at run time")

    monkeypatch.setattr(query_routes, "validate_sql_semantics", unexpected_semantic_validation)

    all_rows = client.post(f"/api/v1/saved-views/{view['id']}/run", json={
        "page": 1, "page_size": 10,
    })
    assert all_rows.status_code == 200, all_rows.text
    assert all_rows.json()["page_dsl"]["page"]["componentName"] == "Page"
    assert all_rows.json()["total"] == 4
    assert all_rows.json()["insights"] is None
    assert all_rows.json()["rows"] == [
        {"id": 1, "city": "Shanghai", "revenue": 120.5},
        {"id": 2, "city": "Beijing", "revenue": 90.0},
        {"id": 3, "city": "Shanghai", "revenue": 205.0},
        {"id": 4, "city": "Shenzhen", "revenue": 70.0},
    ]
    assert {item["field"] for item in all_rows.json()["filter_dsl"]["filters"]} == {
        "id", "city", "revenue",
    }

    def unexpected_model(*_args, **_kwargs):
        raise AssertionError("saved views must not regenerate a Text2SQL plan")

    monkeypatch.setattr(main, "generate_saved_view_filter_values", unexpected_model)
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


def test_saved_view_generates_insights_from_latest_filtered_rows(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(app)
    created = client.post("/api/v1/saved-views", json={
        "name": "城市营收", "question": "列出各城市营收",
        "sql": "SELECT city, revenue FROM sales ORDER BY id",
        "query_spec": {},
        "insights_requested": True,
    })
    assert created.status_code == 200, created.text
    assert created.json()["insights_requested"] is True

    # 保存后插入的新数据也应进入本次建议分析。
    with sqlite3.connect(tmp_path / "saved-view.db") as connection:
        connection.execute(
            "INSERT INTO sales (city, revenue, created_at) "
            "VALUES ('Shanghai', 999, '2026-10-16 12:00:00')"
        )

    insight_calls = []

    async def capture_insight_input(**kwargs):
        insight_calls.append(kwargs)
        if not kwargs["rows"]:
            return main.BusinessInsights(status="insufficient_data", summary="查询没有返回数据。")
        return main.BusinessInsights(status="available", summary="基于最新筛选结果生成。")

    monkeypatch.setattr(main, "generate_business_insights", capture_insight_input)
    view_id = created.json()["id"]
    response = client.post(f"/api/v1/saved-views/{view_id}/run", json={
        "filters": [{"field": "city", "operator": "equals", "value": "Shanghai"}],
        "page": 2,
        "page_size": 1,
    })

    assert response.status_code == 200, response.text
    assert response.json()["total"] == 3
    assert response.json()["insights"]["summary"] == "基于最新筛选结果生成。"
    assert len(insight_calls) == 1
    assert insight_calls[0]["rows"] == [
        {"city": "Shanghai", "revenue": 120.5},
        {"city": "Shanghai", "revenue": 205.0},
        {"city": "Shanghai", "revenue": 999.0},
    ]
    assert "Shanghai" in insight_calls[0]["question"]
    assert insight_calls[0]["truncated"] is False

    # 翻页/导出请求可以跳过模型调用，复用上一份建议。
    skipped = client.post(f"/api/v1/saved-views/{view_id}/run", json={
        "include_insights": False,
        "page": 1,
        "page_size": 1,
    })
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["insights"] is None
    assert len(insight_calls) == 1

    empty = client.post(f"/api/v1/saved-views/{view_id}/run", json={
        "filters": [{"field": "city", "operator": "equals", "value": "Guangzhou"}],
    })
    assert empty.status_code == 200, empty.text
    assert empty.json()["total"] == 0
    assert empty.json()["insights"]["status"] == "insufficient_data"


def test_saved_view_insight_failure_does_not_fail_query(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(app)
    created = client.post("/api/v1/saved-views", json={
        "name": "城市营收", "question": "列出各城市营收",
        "sql": "SELECT city, revenue FROM sales", "query_spec": {},
        "insights_requested": True,
    })
    assert created.status_code == 200, created.text

    async def failed_insights(**_kwargs):
        raise main.Text2SQLError("模型暂不可用")

    monkeypatch.setattr(main, "generate_business_insights", failed_insights)
    response = client.post(f"/api/v1/saved-views/{created.json()['id']}/run", json={})

    assert response.status_code == 200, response.text
    assert response.json()["total"] == 4
    assert len(response.json()["rows"]) == 4
    assert response.json()["insights"] == {
        "status": "unavailable",
        "summary": "模型暂不可用",
        "recommendations": [],
        "data_gaps": [],
    }


def test_saved_view_rejects_filter_fields_outside_result(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(app)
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


def test_saved_view_rejects_changed_output_columns(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(app)
    created = client.post("/api/v1/saved-views", json={
        "name": "全部销售数据", "question": "查询全部销售数据",
        "sql": "SELECT * FROM sales", "query_spec": {},
    })
    assert created.status_code == 200, created.text

    with sqlite3.connect(tmp_path / "saved-view.db") as connection:
        connection.execute("ALTER TABLE sales ADD COLUMN region TEXT")

    response = client.post(f"/api/v1/saved-views/{created.json()['id']}/run", json={})

    assert response.status_code == 422
    assert response.json()["detail"] == "查询结果字段结构已变化，请重新保存该视图。"


def test_saved_view_rejects_changed_source_column_type_even_with_empty_filter_result(
    monkeypatch, tmp_path
):
    engine = _view_engine(tmp_path)
    schema = _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(app)
    created = client.post("/api/v1/saved-views", json={
        "name": "城市营收", "question": "列出城市营收",
        "sql": "SELECT city, revenue FROM sales", "query_spec": {},
    })
    assert created.status_code == 200, created.text
    stored_view = saved_views.get_view(created.json()["id"])
    assert stored_view["schema_signature"] == [{
        "table": "sales",
        "columns": [
            {"name": "city", "type": "TEXT"},
            {"name": "created_at", "type": "TEXT"},
            {"name": "id", "type": "INTEGER"},
            {"name": "revenue", "type": "REAL"},
        ],
    }]

    # 重建同名表，保持列名不变，只把 revenue 从 REAL 改为 TEXT。
    with sqlite3.connect(tmp_path / "saved-view.db") as connection:
        connection.execute(
            "CREATE TABLE sales_new (id INTEGER PRIMARY KEY, city TEXT, revenue TEXT, created_at TEXT)"
        )
        connection.execute(
            "INSERT INTO sales_new SELECT id, city, CAST(revenue AS TEXT), created_at FROM sales"
        )
        connection.execute("DROP TABLE sales")
        connection.execute("ALTER TABLE sales_new RENAME TO sales")
    schema[0]["columns"][2]["type"] = "TEXT"

    response = client.post(f"/api/v1/saved-views/{created.json()['id']}/run", json={
        "filters": [{"field": "city", "operator": "equals", "value": "不存在的城市"}],
    })

    assert response.status_code == 422
    assert response.json()["detail"] == "常用视图引用的表结构或字段类型已变化，请重新保存该视图。"


def test_legacy_saved_view_without_schema_signature_remains_runnable(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    schema = _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(app)
    created = client.post("/api/v1/saved-views", json={
        "name": "城市营收", "question": "列出城市营收",
        "sql": "SELECT city, revenue FROM sales", "query_spec": {},
    })
    assert created.status_code == 200, created.text

    # 模拟历史文件里的视图：没有新增的 Schema 基线字段。
    stored_views = saved_views._read_views()
    stored_views[0].pop("schema_signature")
    saved_views._write_views(stored_views)
    schema[0]["columns"][2]["type"] = "TEXT"

    response = client.post(f"/api/v1/saved-views/{created.json()['id']}/run", json={})

    assert response.status_code == 200, response.text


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

    monkeypatch.setattr(filter_routes, "generate_saved_view_filter_fields", parsed_filters)
    client = TestClient(app)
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
    client = TestClient(app)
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
    client = TestClient(app)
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
    assert response.json()["page_dsl"]["page"]["componentName"] == "Page"


def test_saved_view_page_dsl_layout_is_saved_and_legacy_dsl_is_wrapped(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(app)
    created = client.post("/api/v1/saved-views", json={
        "name": "布局顺序", "question": "列出城市营收",
        "sql": "SELECT id, city, revenue FROM sales ORDER BY id",
        "query_spec": {},
    })
    assert created.status_code == 200, created.text

    page_dsl = created.json()["page_dsl"]
    children = page_dsl["page"]["children"]
    page_dsl["page"]["children"] = [children[0], children[2], children[1], children[3], children[4]]
    custom = client.post("/api/v1/saved-views", json={
        "name": "自定义布局", "question": "列出城市营收",
        "sql": "SELECT id, city, revenue FROM sales ORDER BY id",
        "query_spec": {}, "page_dsl": page_dsl,
    })
    assert custom.status_code == 200, custom.text
    assert [node["componentName"] for node in custom.json()["page_dsl"]["page"]["children"]] == [
        "Header", "Table", "FilterPanel", "Pagination", "InsightsPanel",
    ]

    saved = json.loads(saved_views.VIEWS_PATH.read_text(encoding="utf-8"))
    custom_item = next(item for item in saved if item["id"] == custom.json()["id"])
    legacy_filter_dsl = custom_item["page_dsl"].pop("filterDsl")
    custom_item.pop("page_dsl")
    custom_item["filter_dsl"] = legacy_filter_dsl
    saved_views.VIEWS_PATH.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")

    legacy_run = client.post(f"/api/v1/saved-views/{custom.json()['id']}/run", json={})
    assert legacy_run.status_code == 200, legacy_run.text
    assert legacy_run.json()["page_dsl"]["version"] == 2
    assert legacy_run.json()["page_dsl"]["page"]["componentName"] == "Page"


def test_saved_view_page_dsl_rejects_unregistered_bindings(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(app)
    created = client.post("/api/v1/saved-views", json={
        "name": "城市营收", "question": "列出城市营收",
        "sql": "SELECT id, city, revenue FROM sales ORDER BY id",
        "query_spec": {},
    })
    assert created.status_code == 200, created.text

    saved = json.loads(saved_views.VIEWS_PATH.read_text(encoding="utf-8"))
    item = saved[0]
    table_node = next(
        node for node in item["page_dsl"]["page"]["children"]
        if node["componentName"] == "Table"
    )
    table_node["props"]["rows"] = {"type": "Binding", "value": "result.untrusted"}
    saved_views.VIEWS_PATH.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")

    response = client.post(f"/api/v1/saved-views/{item['id']}/run", json={})
    assert response.status_code == 422
    assert "数据绑定无效" in response.json()["detail"]


def test_saved_view_natural_language_rejects_fields_outside_configured_dsl(monkeypatch, tmp_path):
    engine = _view_engine(tmp_path)
    _configure_saved_view_api(monkeypatch, engine, tmp_path)
    client = TestClient(app)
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
    client = TestClient(app)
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
