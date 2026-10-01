"""Evidence-based business recommendations from executed query results."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from pydantic import ValidationError

from app.config import get_settings
from app.schemas import BusinessInsights
from app.text2sql import Text2SQLError

_BUSINESS_INSIGHT_REQUEST = re.compile(
    r"营销.{0,12}(建议|策略|方案)|经营建议|经营策略|业务建议|运营建议|运营策略|"
    r"数据优化建议|数据优化策略|优化建议|优化策略|优化方案|增长建议|"
    r"提出.{0,8}(建议|策略|方案)|给.{0,8}(建议|策略|方案)|"
    r"如何(提升|改进|优化)|怎么(提升|改进|优化)|"
    r"recommend(?:ations?)?|marketing (?:advice|strategy)|business (?:insights?|strategy)",
    re.IGNORECASE,
)
MAX_INSIGHT_ROWS = 25


def requests_business_insights(question: str) -> bool:
    """Return true only when the user explicitly asks for business advice."""
    if re.search(r"(?:sql|查询|数据库)(?:性能|执行计划|索引)?优化", question, re.IGNORECASE):
        return False
    return bool(_BUSINESS_INSIGHT_REQUEST.search(question))


def conversation_requests_business_insights(
    question: str, conversation: list[dict[str, str]]
) -> bool:
    return requests_business_insights(question) or any(
        turn.get("role") == "user" and requests_business_insights(turn.get("content", ""))
        for turn in conversation
    )


async def generate_business_insights(
    *,
    question: str,
    sql: str,
    summary: str,
    columns: list[str],
    rows: list[dict[str, Any]],
    schema: list[dict[str, Any]],
    truncated: bool,
    result_sets: list[dict[str, Any]] | None = None,
) -> BusinessInsights:
    if not rows:
        return BusinessInsights(
            status="insufficient_data",
            summary="查询没有返回数据，暂时无法提出有数据依据的建议。",
            data_gaps=["先确认查询范围和筛选条件是否符合预期。"],
        )
    settings = get_settings()
    if not settings.llm_api_key:
        raise Text2SQLError("未配置模型 API Key，无法生成经营分析建议。")

    limited_rows = rows[:MAX_INSIGHT_ROWS]
    analyses = [
        {
            "analysis": item.get("question"),
            "summary": item.get("summary"),
            "sql": item.get("sql"),
            "columns": item.get("columns", []),
            "rows": [],
            "source_rows": item.get("rows", []),
        }
        for item in (result_sets or [])
    ]
    row_index = 0
    while row_index < MAX_INSIGHT_ROWS and any(row_index < len(item["source_rows"]) for item in analyses):
        for item in analyses:
            if row_index < len(item["source_rows"]) and sum(len(entry["rows"]) for entry in analyses) < MAX_INSIGHT_ROWS:
                item["rows"].append(item["source_rows"][row_index])
        row_index += 1
    for item in analyses:
        item.pop("source_rows")
    input_data = {
        "question": question,
        "executed_sql": sql,
        "query_summary": summary,
        "available_columns": columns,
        "available_schema": [
            {"table": table.get("name"), "columns": [column.get("name") for column in table.get("columns", [])]}
            for table in schema
        ],
        "result_rows": limited_rows,
        "analysis_results": analyses,
        "result_rows_shown": len(limited_rows),
        "result_was_truncated": truncated or len(rows) > len(limited_rows),
    }
    system_prompt = (
        "You are a cautious business analyst. The SQL has already been executed. "
        "Write all user-facing text in Simplified Chinese. Keep the summary to at most two short sentences "
        "and return no more than five data_gaps. "
        "Use executed_sql to understand the query's filters and time range. Do not say a filter is "
        "unverified when the SQL shows it was applied. Distinguish columns absent from result_rows "
        "from columns absent from available_schema; do not claim a schema field is unavailable when "
        "it exists there. Use only the supplied question, schema, columns, and result rows. Do not invent market facts, "
        "causal explanations, missing metrics, or outcomes. If the result is too small or lacks the "
        "metrics needed to support a specific business action, return status insufficient_data and "
        "recommend only what data to collect next. Every recommendation must cite at least one exact "
        "field and value present in result_rows or analysis_results. When multiple analyses are supplied, "
        "set evidence.analysis to the exact analysis label so the user can find the source table. "
        "Do not cite derived values that are absent from rows. "
        "If rows were truncated, disclose that limitation. Return only a JSON object with this shape: "
        '{"status":"available|insufficient_data","summary":"...",'
        '"recommendations":[{"title":"...","evidence":[{"field":"exact result column",'
        '"value":"exact value from that column","analysis":"exact analysis label or null",'
        '"explanation":"..."}],"action":"...",'
        '"metric_to_track":"...","caveat":"..."}],"data_gaps":["..."]}. '
        "Use an empty recommendations array when evidence is insufficient."
    )
    endpoint = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                endpoint,
                headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                json={
                    "model": settings.llm_model,
                    "temperature": 0,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {
                            "role": "user",
                            "content": json.dumps(input_data, ensure_ascii=False, default=str),
                        },
                    ],
                },
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise Text2SQLError("调用经营分析模型失败，请检查模型配置或服务状态。") from exc

    if not isinstance(content, str):
        raise Text2SQLError("经营分析模型没有返回文本。")
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    try:
        analysis = BusinessInsights.model_validate_json(content)
    except (ValidationError, ValueError) as exc:
        raise Text2SQLError("经营分析模型返回格式无效。") from exc

    if analysis.status != "available":
        analysis.recommendations = []
        return analysis
    analysis.recommendations = analysis.recommendations[:3]
    analysis.data_gaps = analysis.data_gaps[:5]

    grounded_recommendations = [
        recommendation
        for recommendation in analysis.recommendations
        if recommendation.evidence
        and all(
            _evidence_matches(evidence, columns, limited_rows, analyses)
            for evidence in recommendation.evidence
        )
    ]
    if not grounded_recommendations:
        return BusinessInsights(
            status="insufficient_data",
            summary="模型给出的建议无法关联到查询结果中的字段和值，因此不展示推断性建议。",
            data_gaps=analysis.data_gaps,
        )
    analysis.recommendations = grounded_recommendations
    if truncated or len(rows) > len(limited_rows):
        analysis.data_gaps = list(dict.fromkeys([*analysis.data_gaps, "查询结果已截断，建议扩大聚合查询后再分析。"]))
    return analysis


def _same_value(left: Any, right: Any) -> bool:
    if left == right:
        return True
    if left is None or right is None:
        return False
    try:
        return Decimal(str(left)) == Decimal(str(right))
    except InvalidOperation:
        return str(left) == str(right)


def _evidence_matches(evidence, columns, rows, analyses):
    if evidence.analysis:
        matches = [item for item in analyses if item.get("analysis") == evidence.analysis]
        return len(matches) == 1 and evidence.field in matches[0]["columns"] and any(
            evidence.field in row and _same_value(evidence.value, row[evidence.field])
            for row in matches[0]["rows"]
        )
    if len(analyses) > 1:
        return False
    return evidence.field in columns and any(
        evidence.field in row and _same_value(evidence.value, row[evidence.field]) for row in rows
    )
