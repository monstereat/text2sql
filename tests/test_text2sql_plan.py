import asyncio
import json
from types import SimpleNamespace

import pytest

from app.domain.schemas import BusinessQuerySpec
from app.harness.contracts import ModelCallResult
from app.workflows.text2sql import Text2SQLError
from app.workflows.text2sql import context as model_context
from app.workflows.text2sql import planner as text2sql


class _FakeGateway:
    def __init__(self, content: str) -> None:
        self.content = content

    async def ainvoke_text(self, messages, *, prompt_version, operation, extra_metadata=None):
        return ModelCallResult(
            content=self.content,
            model="test-model",
            prompt_version=prompt_version,
            latency_ms=1,
        )


def _install_fake_gateway(monkeypatch, content: str) -> None:
    gateway = _FakeGateway(content)
    monkeypatch.setattr(model_context, "get_model_gateway", lambda: gateway)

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
    _install_fake_gateway(monkeypatch, response)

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
    _install_fake_gateway(monkeypatch, response)

    plan = asyncio.run(text2sql.generate_plan("订单数和金额", [], "sqlite"))

    assert len(plan.queries) == 2
    assert plan.queries[0].question == "订单总数"
    assert plan.sql == plan.queries[0].sql


def test_generate_plan_rejects_more_than_four_analyses(monkeypatch) -> None:
    response = json.dumps({"action": "execute", "queries": [{"sql": "SELECT 1"}] * 5})
    monkeypatch.setattr(text2sql, "get_settings", lambda: SimpleNamespace(
        llm_api_key="test-key", llm_base_url="https://example.invalid/v1", llm_model="test"
    ))
    _install_fake_gateway(monkeypatch, response)

    with pytest.raises(Text2SQLError, match="最多支持 4 项"):
        asyncio.run(text2sql.generate_plan("复合查询", [], "sqlite"))


def test_generate_plan_rejects_unstructured_sql_response(monkeypatch) -> None:
    monkeypatch.setattr(text2sql, "get_settings", lambda: SimpleNamespace(
        llm_api_key="test-key", llm_base_url="https://example.invalid/v1", llm_model="test"
    ))
    _install_fake_gateway(monkeypatch, "SELECT COUNT(*) FROM orders")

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
    _install_fake_gateway(monkeypatch, content)

    with pytest.raises(Text2SQLError, match="未能从问题中提取"):
        asyncio.run(text2sql.generate_plan("一共有多少位客户？", [], "sqlite"))
