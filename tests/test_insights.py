import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import insights

CASES_PATH = Path(__file__).resolve().parents[1] / "evals" / "insight_intent_cases.jsonl"


@pytest.mark.parametrize(
    "case",
    [json.loads(line) for line in CASES_PATH.read_text(encoding="utf-8").splitlines()],
    ids=lambda case: case["id"],
)
def test_business_insight_intent_regression(case: dict) -> None:
    assert insights.requests_business_insights(case["question"]) is case["expected"]


def test_business_insight_request_survives_clarification_turn() -> None:
    conversation = [
        {"role": "user", "content": "统计城市收入并给出营销建议"},
        {"role": "assistant", "content": "请补充时间范围。"},
    ]

    assert insights.conversation_requests_business_insights("最近一个月", conversation)
    assert not insights.conversation_requests_business_insights("最近一个月", [])


class _FakeResponse:
    def __init__(self, content: str) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"choices": [{"message": {"content": self.content}}]}


def test_generate_business_insights_keeps_result_grounded(monkeypatch) -> None:
    class FakeAsyncClient:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def post(self, *_args, **_kwargs):
            return _FakeResponse(
                json.dumps(
                    {
                        "status": "available",
                        "summary": "查询显示上海订单金额较高。",
                        "recommendations": [
                            {
                                "title": "验证城市差异",
                                "evidence": [
                                    {
                                        "field": "city",
                                        "value": "Shanghai",
                                        "explanation": "该城市出现在本次结果中。",
                                    },
                                    {
                                        "field": "paid_revenue",
                                        "value": 325.5,
                                        "explanation": "这是结果中的已支付金额。",
                                    },
                                ],
                                "action": "扩大观察周期后再决定预算调整。",
                                "metric_to_track": "每周城市已支付金额",
                                "caveat": "当前样本量很小。",
                            }
                        ],
                        "data_gaps": ["需要更长时间范围的数据。"],
                    },
                    ensure_ascii=False,
                )
            )

    monkeypatch.setattr(insights.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        insights,
        "get_settings",
        lambda: SimpleNamespace(
            llm_api_key="test-key",
            llm_base_url="https://llm.example/v1",
            llm_model="test-model",
        ),
    )

    result = asyncio.run(
        insights.generate_business_insights(
            question="比较城市营收并给出营销建议",
            sql="SELECT city, paid_revenue FROM results",
            summary="查询返回两行。",
            columns=["city", "paid_revenue"],
            rows=[{"city": "Shanghai", "paid_revenue": 325.5}],
            schema=[],
            truncated=False,
        )
    )

    assert result.status == "available"
    assert result.recommendations[0].evidence[1].value == 325.5


def test_generate_business_insights_rejects_unmatched_evidence(monkeypatch) -> None:
    class FakeAsyncClient:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def post(self, *_args, **_kwargs):
            return _FakeResponse(
                json.dumps(
                    {
                        "status": "available",
                        "summary": "结果支持建议。",
                        "recommendations": [
                            {
                                "title": "虚构建议",
                                "evidence": [
                                    {
                                        "field": "conversion_rate",
                                        "value": 0.8,
                                        "explanation": "模型生成的字段。",
                                    }
                                ],
                                "action": "增加投放。",
                                "metric_to_track": "转化率",
                                "caveat": "无。",
                            }
                        ],
                        "data_gaps": [],
                    }
                )
            )

    monkeypatch.setattr(insights.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        insights,
        "get_settings",
        lambda: SimpleNamespace(
            llm_api_key="test-key",
            llm_base_url="https://llm.example/v1",
            llm_model="test-model",
        ),
    )

    result = asyncio.run(
        insights.generate_business_insights(
            question="给出营销建议",
            sql="SELECT city FROM customers",
            summary="查询返回一行。",
            columns=["city"],
            rows=[{"city": "Shanghai"}],
            schema=[],
            truncated=False,
        )
    )

    assert result.status == "insufficient_data"
    assert result.recommendations == []


def test_multi_analysis_recommendation_must_name_its_source(monkeypatch) -> None:
    class FakeAsyncClient:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def post(self, *_args, **kwargs):
            payload = json.loads(kwargs["json"]["messages"][1]["content"])
            assert [item["analysis"] for item in payload["analysis_results"]] == ["订单数", "城市营收"]
            return _FakeResponse(json.dumps({
                "status": "available",
                "summary": "可按城市营收进一步核验。",
                "recommendations": [{
                    "title": "优先复核城市表现",
                    "evidence": [{
                        "field": "revenue", "value": 25,
                        "analysis": "城市营收", "explanation": "金额来自城市营收结果。",
                    }],
                    "action": "扩大观察周期后再评估。",
                    "metric_to_track": "城市营收",
                    "caveat": "结果范围有限。",
                }],
                "data_gaps": [],
            }))

    monkeypatch.setattr(insights.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(insights, "get_settings", lambda: SimpleNamespace(
        llm_api_key="test-key", llm_base_url="https://llm.example/v1", llm_model="test-model"
    ))
    result = asyncio.run(insights.generate_business_insights(
        question="统计订单并给出营销建议", sql="SELECT ...", summary="多项结果",
        columns=["count", "city", "revenue"], rows=[{"count": 3}, {"city": "上海", "revenue": 25}],
        schema=[], truncated=False,
        result_sets=[
            {"question": "订单数", "columns": ["count"], "rows": [{"count": 3}]},
            {"question": "城市营收", "columns": ["city", "revenue"], "rows": [{"city": "上海", "revenue": 25}]},
        ],
    ))

    assert result.status == "available"
    assert result.recommendations[0].evidence[0].analysis == "城市营收"


def test_generate_business_insights_skips_model_for_empty_results(monkeypatch) -> None:
    def unexpected_client(**_kwargs):
        raise AssertionError("empty results must not call the model")

    monkeypatch.setattr(insights.httpx, "AsyncClient", unexpected_client)
    monkeypatch.setattr(
        insights,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key="", llm_base_url="", llm_model=""),
    )

    result = asyncio.run(
        insights.generate_business_insights(
            question="给出营销建议",
            sql="SELECT city FROM customers WHERE 1 = 0",
            summary="查询未返回数据。",
            columns=["city"],
            rows=[],
            schema=[],
            truncated=False,
        )
    )

    assert result.status == "insufficient_data"
    assert result.recommendations == []
