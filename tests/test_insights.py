import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.harness.contracts import ModelCallResult
from app.workflows import insights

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


@pytest.mark.parametrize(
    "question",
    [
        "按月份统计销售额并做行情分析",
        "分析本月销售行情",
        "查看市场行情怎么样",
        "分析市场情况并给出建议",
    ],
)
def test_market_analysis_requests_grounded_business_insights(question: str) -> None:
    assert insights.requests_business_insights(question)


class _FakeModelResult:
    def __init__(self, content: str) -> None:
        self.content = content


def _fake_model_gateway(responses: list[_FakeModelResult], requests: list[dict] | None = None):
    """让生成建议和二次复核分别拿到预设 LangChain 网关响应。"""

    class FakeGateway:
        async def ainvoke_text(self, messages, *, prompt_version, operation, extra_metadata=None):
            if requests is not None:
                requests.append(
                    {
                        "messages": messages,
                        "prompt_version": prompt_version,
                        "operation": operation,
                    }
                )
            response = responses.pop(0)
            return ModelCallResult(
                content=response.content,
                model="test-model",
                prompt_version=prompt_version,
                latency_ms=1,
            )

    return FakeGateway()


def _json_response(payload: dict) -> _FakeModelResult:
    return _FakeModelResult(json.dumps(payload, ensure_ascii=False))


def _install_fake_gateway(monkeypatch, responses, requests=None) -> None:
    """Install one stable fake gateway for the whole domain call."""

    gateway = _fake_model_gateway(responses, requests)
    monkeypatch.setattr(insights, "get_model_gateway", lambda: gateway)


def _payload_from_messages(messages) -> dict:
    """Extract the structured payload from the wrapped LangChain human message."""

    content = messages[-1].content
    start = content.index(">\n", content.index("<data_source")) + 2
    end = content.rindex("\n</data_source>")
    return json.loads(content[start:end])


def test_generate_business_insights_keeps_result_grounded(monkeypatch) -> None:
    requests = []
    _install_fake_gateway(
        monkeypatch,
            [
                _json_response(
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
                    }
                ),
                _json_response(
                    {
                        "reviews": [
                            {
                                "recommendation_id": "recommendation_1",
                                "supported": True,
                                "claim_reviews": [
                                    {"statement": "上海营收出现在本次结果中。", "supported": True, "reason": "结果中有对应字段和值。"}
                                ],
                                "evidence_reviews": [
                                    {"evidence_id": "recommendation_1_evidence_1", "supported": True},
                                    {"evidence_id": "recommendation_1_evidence_2", "supported": True},
                                ],
                            }
                        ]
                    }
                ),
            ],
            requests,
    )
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
    review_payload = _payload_from_messages(requests[1]["messages"])
    assert [item["evidence"][0]["evidence_id"] for item in review_payload["recommendations_to_review"]] == [
        "recommendation_1_evidence_1"
    ]
    assert len(review_payload["recommendations_to_review"][0]["evidence"]) == 2


def test_generate_business_insights_rejects_unmatched_evidence(monkeypatch) -> None:
    _install_fake_gateway(
        monkeypatch,
            [
                _json_response(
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
            ]
    )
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

def test_second_review_drops_only_recommendation_with_unsupported_claim(monkeypatch) -> None:
    recommendation = {
        "title": "继续观察本次营收",
        "evidence": [{"field": "revenue", "value": 325.5, "explanation": "本次结果中的营收。"}],
        "action": "扩大观察周期，再评估后续变化。",
        "metric_to_track": "每日营收",
        "caveat": "样本范围有限。",
    }
    risky_recommendation = {
        "title": "大幅增加投放预算",
        "evidence": [{"field": "city", "value": "Shanghai", "explanation": "结果中有上海。"}],
        "action": "下周将预算提高 50%。",
        "metric_to_track": "广告回报率",
        "caveat": "需要持续观察。",
    }
    _install_fake_gateway(
        monkeypatch,
            [
                _json_response(
                    {
                        "status": "available",
                        "summary": "结果包含上海城市记录。",
                        "recommendations": [recommendation, risky_recommendation],
                        "data_gaps": [],
                    }
                ),
                _json_response(
                    {
                        "reviews": [
                            {
                                "recommendation_id": "recommendation_1",
                                "supported": True,
                                "claim_reviews": [
                                    {"statement": "本次营收是 325.5。", "supported": True, "reason": "结果中有对应数值。"}
                                ],
                                "evidence_reviews": [
                                    {"evidence_id": "recommendation_1_evidence_1", "supported": True}
                                ],
                            },
                            {
                                "recommendation_id": "recommendation_2",
                                "supported": False,
                                "claim_reviews": [
                                    {
                                        "statement": "下周增加 50% 预算会有效。",
                                        "supported": False,
                                        "reason": "查询结果没有预算或广告效果数据。",
                                    }
                                ],
                                "evidence_reviews": [
                                    {"evidence_id": "recommendation_2_evidence_1", "supported": True}
                                ],
                            },
                        ]
                    }
                ),
            ]
    )
    monkeypatch.setattr(
        insights,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key="test-key", llm_base_url="https://llm.example/v1", llm_model="test-model"),
    )

    result = asyncio.run(
        insights.generate_business_insights(
            question="统计上海营收并给出建议",
            sql="SELECT city, revenue FROM results",
            summary="上海营收为 325.5。",
            columns=["city", "revenue"],
            rows=[{"city": "Shanghai", "revenue": 325.5}],
            schema=[],
            truncated=False,
        )
    )

    assert result.status == "available"
    assert [item.title for item in result.recommendations] == ["继续观察本次营收"]


def test_second_review_fails_closed_when_an_evidence_item_is_missing(monkeypatch) -> None:
    recommendation = {
        "title": "核对城市和营收",
        "evidence": [
            {"field": "city", "value": "Shanghai", "explanation": "城市出现在结果中。"},
            {"field": "revenue", "value": 325.5, "explanation": "营收来自结果。"},
        ],
        "action": "扩大观察周期。",
        "metric_to_track": "城市营收",
        "caveat": "样本有限。",
    }
    _install_fake_gateway(
        monkeypatch,
            [
                _json_response(
                    {"status": "available", "summary": "查询完成。", "recommendations": [recommendation], "data_gaps": []}
                ),
                _json_response(
                    {
                        "reviews": [
                            {
                                "recommendation_id": "recommendation_1",
                                "supported": True,
                                "claim_reviews": [
                                    {"statement": "结果包含上海营收。", "supported": True, "reason": "与结果一致。"}
                                ],
                                "evidence_reviews": [
                                    {"evidence_id": "recommendation_1_evidence_1", "supported": True}
                                ],
                            }
                        ]
                    }
                ),
            ]
    )
    monkeypatch.setattr(
        insights,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key="test-key", llm_base_url="https://llm.example/v1", llm_model="test-model"),
    )

    result = asyncio.run(
        insights.generate_business_insights(
            question="给出营销建议",
            sql="SELECT city, revenue FROM results",
            summary="查询完成。",
            columns=["city", "revenue"],
            rows=[{"city": "Shanghai", "revenue": 325.5}],
            schema=[],
            truncated=False,
        )
    )

    assert result.status == "insufficient_data"
    assert result.recommendations == []


def test_multi_analysis_recommendation_must_name_its_source(monkeypatch) -> None:
    requests = []
    _install_fake_gateway(
        monkeypatch,
            [
                _json_response(
                    {
                        "status": "available",
                        "summary": "可按城市营收进一步核验。",
                        "recommendations": [
                            {
                                "title": "优先复核城市表现",
                                "evidence": [
                                    {
                                        "field": "revenue",
                                        "value": 25,
                                        "analysis": "城市营收",
                                        "explanation": "金额来自城市营收结果。",
                                    }
                                ],
                                "action": "扩大观察周期后再评估。",
                                "metric_to_track": "城市营收",
                                "caveat": "结果范围有限。",
                            }
                        ],
                        "data_gaps": [],
                    }
                ),
                _json_response(
                    {
                        "reviews": [
                            {
                                "recommendation_id": "recommendation_1",
                                "supported": True,
                                "claim_reviews": [
                                    {"statement": "城市营收结果有 25。", "supported": True, "reason": "结果中存在该数值。"}
                                ],
                                "evidence_reviews": [
                                    {"evidence_id": "recommendation_1_evidence_1", "supported": True}
                                ],
                            }
                        ]
                    }
                ),
            ],
            requests,
    )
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
    generation_input = _payload_from_messages(requests[0]["messages"])
    review_input = _payload_from_messages(requests[1]["messages"])
    assert [item["analysis"] for item in generation_input["analysis_results"]] == ["订单数", "城市营收"]
    assert [item["analysis"] for item in review_input["result_sources"]] == ["订单数", "城市营收"]


def test_generate_business_insights_skips_model_for_empty_results(monkeypatch) -> None:
    def unexpected_gateway():
        raise AssertionError("empty results must not call the model")

    monkeypatch.setattr(insights, "get_model_gateway", unexpected_gateway)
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
