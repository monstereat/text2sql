import asyncio
import json
from types import SimpleNamespace

import pytest

from app import text2sql
from app.schemas import BusinessQuerySpec
from app.text2sql import Text2SQLError


class _Response:
    def __init__(self, content: str) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"choices": [{"message": {"content": self.content}}]}


class _Client:
    def __init__(self, content: str) -> None:
        self.content = content

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def post(self, *_args, **_kwargs) -> _Response:
        return _Response(self.content)


def test_generate_plan_parses_structured_business_intent(monkeypatch) -> None:
    response = json.dumps({
        "action": "execute",
        "sql": "SELECT SUM(amount) AS paid_revenue FROM orders WHERE status = 'paid'",
        "query_spec": {
            "metrics": ["paid_revenue"],
            "dimensions": [],
            "time_range": None,
            "filters": [],
            "order_by": [],
            "limit": None,
        },
    })
    monkeypatch.setattr(text2sql, "get_settings", lambda: SimpleNamespace(
        llm_api_key="test-key", llm_base_url="https://example.invalid/v1", llm_model="test"
    ))
    monkeypatch.setattr(text2sql.httpx, "AsyncClient", lambda **_kwargs: _Client(response))

    plan = asyncio.run(text2sql.generate_plan("已支付营收是多少？", [], "sqlite"))

    assert plan.query_spec == BusinessQuerySpec(metrics=["paid_revenue"])
    assert plan.sql.startswith("SELECT SUM(amount)")


def test_generate_plan_parses_multiple_independent_analyses(monkeypatch) -> None:
    response = json.dumps({
        "action": "execute",
        "queries": [
            {
                "question": "订单总数",
                "sql": "SELECT COUNT(*) AS order_count FROM orders",
                "query_spec": {"metrics": ["order_count"]},
            },
            {
                "question": "订单金额",
                "sql": "SELECT SUM(amount) AS revenue FROM orders",
                "query_spec": {"metrics": ["revenue"]},
            },
        ],
    })
    monkeypatch.setattr(text2sql, "get_settings", lambda: SimpleNamespace(
        llm_api_key="test-key", llm_base_url="https://example.invalid/v1", llm_model="test"
    ))
    monkeypatch.setattr(text2sql.httpx, "AsyncClient", lambda **_kwargs: _Client(response))

    plan = asyncio.run(text2sql.generate_plan("订单数和金额", [], "sqlite"))

    assert len(plan.queries) == 2
    assert plan.queries[0].question == "订单总数"
    assert plan.sql == plan.queries[0].sql


def test_generate_plan_rejects_more_than_four_analyses(monkeypatch) -> None:
    response = json.dumps({"action": "execute", "queries": [{"sql": "SELECT 1"}] * 5})
    monkeypatch.setattr(text2sql, "get_settings", lambda: SimpleNamespace(
        llm_api_key="test-key", llm_base_url="https://example.invalid/v1", llm_model="test"
    ))
    monkeypatch.setattr(text2sql.httpx, "AsyncClient", lambda **_kwargs: _Client(response))

    with pytest.raises(Text2SQLError, match="最多支持 4 项"):
        asyncio.run(text2sql.generate_plan("复合查询", [], "sqlite"))


def test_generate_plan_rejects_unstructured_sql_response(monkeypatch) -> None:
    monkeypatch.setattr(text2sql, "get_settings", lambda: SimpleNamespace(
        llm_api_key="test-key", llm_base_url="https://example.invalid/v1", llm_model="test"
    ))
    monkeypatch.setattr(
        text2sql.httpx, "AsyncClient", lambda **_kwargs: _Client("SELECT COUNT(*) FROM orders")
    )

    with pytest.raises(Text2SQLError, match="结构化业务意图"):
        asyncio.run(text2sql.generate_plan("订单有几笔？", [], "sqlite"))


def test_generate_plan_rejects_empty_business_intent(monkeypatch) -> None:
    content = json.dumps({
        "action": "execute",
        "sql": "SELECT COUNT(*) FROM orders",
        "query_spec": {},
    })
    monkeypatch.setattr(text2sql, "get_settings", lambda: SimpleNamespace(
        llm_api_key="test-key", llm_base_url="https://example.invalid/v1", llm_model="test"
    ))
    monkeypatch.setattr(text2sql.httpx, "AsyncClient", lambda **_kwargs: _Client(content))

    with pytest.raises(Text2SQLError, match="未能从问题中提取"):
        asyncio.run(text2sql.generate_plan("一共有多少位客户？", [], "sqlite"))
