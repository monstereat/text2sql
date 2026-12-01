from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.api.main import app
from app.api.routes import query as main
from app.domain.schemas import BusinessInsights, BusinessQuerySpec
from app.workflows.text2sql import PlannedQuery, QueryPlan, Text2SQLError


def _query_engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'fixture.db'}")
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE orders (id INTEGER PRIMARY KEY, amount REAL, status TEXT)")
        )
        connection.execute(
            text("INSERT INTO orders (amount, status) VALUES (10, 'paid'), (20, 'refunded')")
        )
    return engine


def test_query_can_clarify_then_continue_same_session(monkeypatch, tmp_path) -> None:
    engine = _query_engine(tmp_path)
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(
        main, "get_schema", lambda: [{"name": "orders", "columns": [], "relationships": []}]
    )
    observed_context = []

    async def fake_generate_plan(question, *args, **kwargs):
        observed_context.extend(kwargs.get("conversation") or [])
        if question == "营收是多少？":
            return QueryPlan(action="clarify", clarification_question="请指定统计时间范围。")
        return QueryPlan(action="execute", sql="SELECT SUM(amount) AS revenue FROM orders")

    monkeypatch.setattr(main, "generate_plan", fake_generate_plan)
    client = TestClient(app)

    first = client.post("/api/v1/query", json={"question": "营收是多少？"})
    session_id = first.json()["session_id"]
    second = client.post(
        "/api/v1/query",
        json={"question": "最近一个月", "session_id": session_id},
    )
    third = client.post(
        "/api/v1/query",
        json={"question": "上面的结果是多少？", "session_id": session_id},
    )

    assert first.json()["status"] == "clarification_required"
    assert second.json()["status"] == "completed"
    assert second.json()["rows"] == [{"revenue": 30.0}]
    assert third.json()["status"] == "completed"
    assert {turn["role"] for turn in observed_context} == {"user", "assistant"}
    assert any("Previous result context" in turn["content"] for turn in observed_context)


def test_ai_sql_execution_error_is_repaired_once(monkeypatch, tmp_path) -> None:
    engine = _query_engine(tmp_path)
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(
        main, "get_schema", lambda: [{"name": "orders", "columns": [], "relationships": []}]
    )

    repair_calls = []

    async def fake_generate_plan(*args, **kwargs):
        repair_context = kwargs.get("repair_context")
        if repair_context:
            repair_calls.append(repair_context)
            return QueryPlan(action="execute", sql="SELECT COUNT(*) AS total FROM orders")
        return QueryPlan(action="execute", sql="SELECT missing_column FROM orders")

    monkeypatch.setattr(main, "generate_plan", fake_generate_plan)

    response = TestClient(app).post(
        "/api/v1/query",
        json={"question": "帮我统计全部订单数总计", "session_id": "repair-test"},
    )

    assert response.status_code == 200
    assert response.json()["rows"] == [{"total": 2}]
    assert len(repair_calls) == 1
    assert "missing_column" in repair_calls[0]["sql"]


def test_semantic_error_is_repaired_once_without_changing_query_intent(monkeypatch, tmp_path) -> None:
    engine = _query_engine(tmp_path)
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(
        main, "get_schema", lambda: [{"name": "orders", "columns": [], "relationships": []}]
    )
    original_spec = BusinessQuerySpec(metrics=["paid_revenue"])
    repair_contexts = []

    async def fake_generate_plan(*_args, **kwargs):
        repair_context = kwargs.get("repair_context")
        if repair_context:
            repair_contexts.append(repair_context)
            return QueryPlan(
                action="execute",
                sql="SELECT SUM(amount) AS paid_revenue FROM orders WHERE status = 'paid'",
                query_spec=original_spec,
            )
        return QueryPlan(
            action="execute",
            sql="SELECT COUNT(*) AS paid_revenue FROM orders WHERE status = 'paid'",
            query_spec=original_spec,
        )

    monkeypatch.setattr(main, "generate_plan", fake_generate_plan)
    response = TestClient(app).post(
        "/api/v1/query",
        json={"question": "已支付营收是多少？", "session_id": "semantic-repair-test"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["rows"] == [{"paid_revenue": 10.0}]
    assert len(repair_contexts) == 1
    assert "语义校验失败" in repair_contexts[0]["error"]
    assert '"metrics":["paid_revenue"]' in repair_contexts[0]["query_spec"]
    assert body["evidence"]["query_spec"]["metrics"] == ["paid_revenue"]
    assert all(check["passed"] for check in body["evidence"]["semantic_checks"])


def test_semantic_repair_uses_second_attempt_when_first_repair_is_still_invalid(monkeypatch, tmp_path) -> None:
    engine = _query_engine(tmp_path)
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(
        main, "get_schema", lambda: [{"name": "orders", "columns": [], "relationships": []}]
    )
    original_spec = BusinessQuerySpec(metrics=["paid_revenue"])
    repair_contexts = []

    async def fake_generate_plan(*_args, **kwargs):
        repair_context = kwargs.get("repair_context")
        if repair_context:
            repair_contexts.append(repair_context)
            sql = (
                "SELECT COUNT(*) AS paid_revenue FROM orders WHERE status = 'paid'"
                if len(repair_contexts) == 1
                else "SELECT SUM(amount) AS paid_revenue FROM orders WHERE status = 'paid'"
            )
            return QueryPlan(action="execute", sql=sql, query_spec=original_spec)
        return QueryPlan(
            action="execute",
            sql="SELECT COUNT(*) AS paid_revenue FROM orders WHERE status = 'paid'",
            query_spec=original_spec,
        )

    monkeypatch.setattr(main, "generate_plan", fake_generate_plan)
    response = TestClient(app).post(
        "/api/v1/query",
        json={"question": "已支付营收是多少？", "session_id": "semantic-repair-twice-test"},
    )

    assert response.status_code == 200
    assert response.json()["rows"] == [{"paid_revenue": 10.0}]
    assert len(repair_contexts) == 2


def test_query_response_includes_chart_suggestion(monkeypatch, tmp_path) -> None:
    engine = _query_engine(tmp_path)
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(
        main, "get_schema", lambda: [{"name": "orders", "columns": [], "relationships": []}]
    )

    async def fake_generate_plan(*args, **kwargs):
        return QueryPlan(
            action="execute",
            sql=(
                "SELECT status AS order_status, SUM(amount) AS amount_total "
                "FROM orders GROUP BY status ORDER BY status"
            ),
        )

    insight_calls = []

    async def unexpected_insights(**_kwargs):
        insight_calls.append(True)
        raise AssertionError("ordinary queries must not call the insight model")

    monkeypatch.setattr(main, "generate_plan", fake_generate_plan)
    monkeypatch.setattr(main, "generate_business_insights", unexpected_insights)
    response = TestClient(app).post(
        "/api/v1/query",
        json={"question": "把订单金额列出来", "session_id": "chart-test"},
    )

    assert response.status_code == 200
    assert response.json()["chart"]["type"] == "bar"
    assert response.json()["insights"] is None
    assert not insight_calls


def test_query_executes_and_returns_each_planned_analysis(monkeypatch, tmp_path) -> None:
    engine = _query_engine(tmp_path)
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(
        main, "get_schema", lambda: [{"name": "orders", "columns": [], "relationships": []}]
    )
    monkeypatch.setattr(main, "get_context", lambda _session: [])
    monkeypatch.setattr(main, "record_turn", lambda *_args: None)
    monkeypatch.setattr(main, "record_query", lambda *_args, **_kwargs: None)

    async def fake_generate_plan(*_args, **_kwargs):
        return QueryPlan(
            action="execute",
            queries=[
                PlannedQuery("订单数", "SELECT COUNT(*) AS order_count FROM orders", BusinessQuerySpec()),
                PlannedQuery("总金额", "SELECT SUM(amount) AS revenue FROM orders", BusinessQuerySpec()),
            ],
        )

    monkeypatch.setattr(main, "generate_plan", fake_generate_plan)
    response = TestClient(app).post(
        "/api/v1/query", json={"question": "订单数和金额分别是多少？"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert [item["question"] for item in body["result_sets"]] == ["订单数", "总金额"]
    assert body["result_sets"][0]["rows"] == [{"order_count": 2}]
    assert body["result_sets"][1]["rows"] == [{"revenue": 30.0}]


def test_multi_analysis_keeps_success_when_another_analysis_fails(monkeypatch, tmp_path) -> None:
    engine = _query_engine(tmp_path)
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(
        main, "get_schema", lambda: [{"name": "orders", "columns": [], "relationships": []}]
    )
    monkeypatch.setattr(main, "get_context", lambda _session: [])
    monkeypatch.setattr(main, "record_turn", lambda *_args: None)
    monkeypatch.setattr(main, "record_query", lambda *_args, **_kwargs: None)

    async def fake_generate_plan(*_args, **kwargs):
        if kwargs.get("repair_context"):
            return QueryPlan(action="clarify", clarification_question="无法修复")
        return QueryPlan(
            action="execute",
            queries=[
                PlannedQuery("订单数", "SELECT COUNT(*) AS order_count FROM orders", BusinessQuerySpec()),
                PlannedQuery("退款数据", "SELECT missing_column FROM orders", BusinessQuerySpec()),
            ],
        )

    monkeypatch.setattr(main, "generate_plan", fake_generate_plan)
    response = TestClient(app).post(
        "/api/v1/query", json={"question": "订单数和退款数据"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "partial"
    assert [item["status"] for item in body["result_sets"]] == ["completed", "failed"]
    assert body["result_sets"][0]["rows"] == [{"order_count": 2}]


def test_registry_template_returns_structured_query_evidence(monkeypatch, tmp_path) -> None:
    engine = _query_engine(tmp_path)
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(
        main, "get_schema", lambda: [{"name": "orders", "columns": [], "relationships": []}]
    )
    monkeypatch.setattr(main, "get_context", lambda _session: [])
    monkeypatch.setattr(main, "record_turn", lambda *_args: None)
    monkeypatch.setattr(main, "record_query", lambda *_args, **_kwargs: None)

    response = TestClient(app).post(
        "/api/v1/query", json={"question": "已支付订单总数是多少？"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "template"
    assert body["evidence"]["query_spec"]["metrics"] == ["paid_order_count"]
    assert body["evidence"]["metric_definitions"][0]["definition"]
    assert body["evidence"]["result_count"] == 1
    assert all(check["passed"] for check in body["evidence"]["semantic_checks"])


def test_query_returns_requested_business_insights(monkeypatch, tmp_path) -> None:
    engine = _query_engine(tmp_path)
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(
        main,
        "get_schema",
        lambda: [{"name": "orders", "columns": [], "relationships": []}],
    )

    async def fake_generate_plan(*_args, **_kwargs):
        return QueryPlan(
            action="execute",
            sql="SELECT status, SUM(amount) AS revenue FROM orders GROUP BY status",
        )

    observed = {}

    async def fake_insights(**kwargs):
        observed.update(kwargs)
        return BusinessInsights(
            status="insufficient_data",
            summary="订单结果不足以支持营销动作。",
            data_gaps=["需要渠道和投放成本。"],
        )

    monkeypatch.setattr(main, "generate_plan", fake_generate_plan)
    monkeypatch.setattr(main, "generate_business_insights", fake_insights)
    response = TestClient(app).post(
        "/api/v1/query",
        json={"question": "统计订单收入并给出经营建议", "session_id": "insight-test"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["rows"] == [{"status": "paid", "revenue": 10.0}, {"status": "refunded", "revenue": 20.0}]
    assert body["insights"]["status"] == "insufficient_data"
    assert body["insights"]["data_gaps"] == ["需要渠道和投放成本。"]
    assert observed["columns"] == ["status", "revenue"]
    assert len(observed["rows"]) == 2


def test_query_results_survive_insight_model_error(monkeypatch, tmp_path) -> None:
    engine = _query_engine(tmp_path)
    monkeypatch.setattr(main, "get_query_engine", lambda: engine)
    monkeypatch.setattr(
        main,
        "get_schema",
        lambda: [{"name": "orders", "columns": [], "relationships": []}],
    )

    async def fake_generate_plan(*_args, **_kwargs):
        return QueryPlan(action="execute", sql="SELECT COUNT(*) AS order_count FROM orders")

    async def failing_insights(**_kwargs):
        raise Text2SQLError("分析模型暂时不可用。")

    monkeypatch.setattr(main, "generate_plan", fake_generate_plan)
    monkeypatch.setattr(main, "generate_business_insights", failing_insights)
    response = TestClient(app).post(
        "/api/v1/query",
        json={"question": "统计订单总数并给出业务建议", "session_id": "insight-error-test"},
    )

    assert response.status_code == 200
    assert response.json()["rows"] == [{"order_count": 2}]
    assert response.json()["insights"]["status"] == "unavailable"
