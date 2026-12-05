"""Evidence-based business recommendations from executed query results."""

# 分析建议模块：基于已执行查询的真实结果生成经营建议，并核实建议引用的证据。
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.domain.prompts import INSIGHT_PROMPT_VERSION, INSIGHT_REVIEW_PROMPT_VERSION
from app.domain.schemas import BusinessInsights
from app.harness.context import ContextBuilder
from app.harness.contracts import ContextKind, ContextSource, ModelErrorCategory, TrustLevel
from app.harness.model_gateway import ModelGatewayError, get_model_gateway
from app.harness.observability import trace_event
from app.workflows.text2sql import Text2SQLError


class ClaimReviewOutput(BaseModel):
    """One factual claim checked by the second reviewer."""

    statement: str
    supported: bool
    reason: str


class EvidenceReviewOutput(BaseModel):
    """Verification result for one evidence item."""

    evidence_id: str
    supported: bool


class RecommendationReviewOutput(BaseModel):
    """Verification result for one recommendation."""

    recommendation_id: str
    supported: bool
    claim_reviews: list[ClaimReviewOutput] = []
    evidence_reviews: list[EvidenceReviewOutput] = []


class InsightReviewOutput(BaseModel):
    """Structured-output envelope for the second review pass."""

    reviews: list[RecommendationReviewOutput] = []

# 识别“要建议”的正则：命中营销/经营/优化建议等说法，或英文 recommend 等关键词。
_BUSINESS_INSIGHT_REQUEST = re.compile(
    r"营销.{0,12}(建议|策略|方案)|经营建议|经营策略|业务建议|运营建议|运营策略|"
    r"数据优化建议|数据优化策略|优化建议|优化策略|优化方案|增长建议|"
    r"行情.{0,6}(分析|趋势|怎么样|如何)|(?:分析|趋势).{0,6}行情|市场分析|市场趋势|"
    r"提出.{0,8}(建议|策略|方案)|给.{0,8}(建议|策略|方案)|"
    r"如何(提升|改进|优化)|怎么(提升|改进|优化)|"
    r"recommend(?:ations?)?|marketing (?:advice|strategy)|business (?:insights?|strategy)",
    re.IGNORECASE,
)
# 送给模型的结果行数上限：控制提示词长度与成本，超长结果只取前若干行。
MAX_INSIGHT_ROWS = 25


def requests_business_insights(question: str) -> bool:
    """Return true only when the user explicitly asks for business advice."""
    # 先排除技术性能优化类问题（如“SQL 优化”），它们不属于经营建议。
    if re.search(r"(?:sql|查询|数据库)(?:性能|执行计划|索引)?优化", question, re.IGNORECASE):
        return False
    # 其余情况按关键词正则判断是否明确索要建议。
    return bool(_BUSINESS_INSIGHT_REQUEST.search(question))


def conversation_requests_business_insights(
    question: str, conversation: list[dict[str, str]]
) -> bool:
    """当前问题或历史对话中任一用户提问要过建议，本次请求就视为要建议。"""

    # 扫描历史轮次，让“展开说说”这类追问也能延续之前的建议需求。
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
    """根据查询结果生成可选建议，只保留能在结果中核实的引用。"""
    # 没有结果就没有证据：直接返回“数据不足”，不调用模型凭空编建议。
    if not rows:
        return BusinessInsights(
            status="insufficient_data",
            summary="查询没有返回数据，暂时无法提出有数据依据的建议。",
            data_gaps=["先确认查询范围和筛选条件是否符合预期。"],
        )
    settings = get_settings()
    # The provider-aware gateway resolves keys and local providers.

    # 主结果只取前 25 行作为证据；完整行数仅用于判断结果是否被截断。
    limited_rows = rows[:MAX_INSIGHT_ROWS]
    # 复合查询的每个分析项单独整理：保留问题、摘要、SQL、列名和原始行。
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
    # 多项分析共用 25 行配额：按行号轮流从各分析项各取一行，避免某项独占。
    row_index = 0
    while row_index < MAX_INSIGHT_ROWS and any(row_index < len(item["source_rows"]) for item in analyses):
        for item in analyses:
            if row_index < len(item["source_rows"]) and sum(len(entry["rows"]) for entry in analyses) < MAX_INSIGHT_ROWS:
                item["rows"].append(item["source_rows"][row_index])
        row_index += 1
    # 临时字段用完即删，避免原样发给模型造成困惑。
    for item in analyses:
        item.pop("source_rows")
    # 组装模型输入：问题、已执行 SQL、摘要、列名、Schema、结果行与截断标记。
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
    # 提示词把模型定位成“谨慎的分析师”：只依据给定数据，禁止编造事实或因果，
    # 且每条建议必须引用结果中真实存在的字段和值，否则会被后续校验过滤。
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
    built_context = ContextBuilder(
        max_input_tokens=getattr(settings, "context_max_input_tokens", 12000),
        reserved_output_tokens=getattr(settings, "context_reserved_output_tokens", 2000),
    ).build(
        system_prompt=system_prompt,
        question="Analyze the supplied query results without inventing evidence.",
        data_sources=[
            ContextSource(
                name="executed_query_evidence",
                content=json.dumps(input_data, ensure_ascii=False, default=str),
                trust=TrustLevel.UNTRUSTED,
                priority=100,
                required=True,
                ref="query.result",
                kind=ContextKind.TOOL,
                protected=True,
            )
        ],
    )
    gateway = get_model_gateway()
    structured_invoke = getattr(gateway, "ainvoke_structured", None)
    content = None
    if callable(structured_invoke):
        try:
            parsed, _model_result = await structured_invoke(
                built_context.messages,
                schema=BusinessInsights,
                prompt_version=INSIGHT_PROMPT_VERSION,
                operation="text2sql.insight",
            )
        except ModelGatewayError as exc:
            if exc.category is not ModelErrorCategory.CONFIG:
                raise Text2SQLError(
                    f"调用经营分析模型失败，请检查模型配置或服务状态。"
                    f"（{exc.category.value}: {exc}）"
                ) from exc
            trace_event("insight.structured_output_fallback", kind="model", reason=str(exc))
        else:
            content = parsed.model_dump_json(exclude_none=True)
    if content is None:
        try:
            model_result = await gateway.ainvoke_text(
                built_context.messages,
                prompt_version=INSIGHT_PROMPT_VERSION,
                operation="text2sql.insight",
            )
        except ModelGatewayError as exc:
            raise Text2SQLError(
                f"调用经营分析模型失败，请检查模型配置或服务状态。"
                f"（{exc.category.value}: {exc}）"
            ) from exc
        content = model_result.content

    # 与其他模块一致的容错：确认文本、剥 Markdown 外壳，再交给 Pydantic 解析。
    if not isinstance(content, str):
        raise Text2SQLError("经营分析模型没有返回文本。")
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    # model_validate_json 直接按 BusinessInsights 模型校验：字段缺失、类型不符在此拦截。
    try:
        analysis = BusinessInsights.model_validate_json(content)
    except (ValidationError, ValueError) as exc:
        raise Text2SQLError("经营分析模型返回格式无效。") from exc

    # 模型自认数据不足时，不展示任何建议，只保留数据缺口提示。
    if analysis.status != "available":
        analysis.recommendations = []
        return analysis
    # 校验通过后再裁剪：最多 3 条建议、5 条数据缺口，保持输出精炼。
    analysis.recommendations = analysis.recommendations[:3]
    analysis.data_gaps = analysis.data_gaps[:5]

    # 逐条核对建议引用的字段和值；有多项分析时，还要注明数据来自哪一项。
    grounded_recommendations = [
        recommendation
        for recommendation in analysis.recommendations
        if recommendation.evidence
        and all(
            _evidence_matches(evidence, columns, limited_rows, analyses)
            for evidence in recommendation.evidence
        )
    ]
    # 所有建议都缺乏可核实证据时，宁可不展示，也不给用户推断性结论。
    if not grounded_recommendations:
        return BusinessInsights(
            status="insufficient_data",
            summary="模型给出的建议无法关联到查询结果中的字段和值，因此不展示推断性建议。",
            data_gaps=analysis.data_gaps,
        )

    # 代码只能确认引用值来自结果，不能判断这些数据是否真的支撑建议；再让模型逐条复核。
    reviewed_ids = await _review_recommendations(
        settings=settings,
        question=question,
        sql=sql,
        summary=summary,
        columns=columns,
        rows=limited_rows,
        analyses=analyses,
        recommendations=grounded_recommendations,
    )
    if reviewed_ids is None:
        return _review_failed(analysis.data_gaps)

    # 复核结果按建议编号逐条对应；没通过的建议不进入最终响应。
    analysis.recommendations = [
        recommendation
        for index, recommendation in enumerate(grounded_recommendations, start=1)
        if f"recommendation_{index}" in reviewed_ids
    ]
    if not analysis.recommendations:
        return _review_failed(analysis.data_gaps)

    # 结果被截断时补一条缺口提示，让用户知道结论可能不完整。
    if truncated or len(rows) > len(limited_rows):
        analysis.data_gaps = list(dict.fromkeys([*analysis.data_gaps, "查询结果已截断，建议扩大聚合查询后再分析。"]))
    return analysis


async def _review_recommendations(
    *,
    settings,
    question: str,
    sql: str,
    summary: str,
    columns: list[str],
    rows: list[dict[str, Any]],
    analyses: list[dict[str, Any]],
    recommendations,
) -> set[str] | None:
    """逐项复核建议和证据；返回通过的建议编号，复核不完整时返回 None。"""

    # 给每条建议和每条证据分配固定编号，避免模型只给整体结论而漏掉单项。
    review_items = []
    for recommendation_index, recommendation in enumerate(recommendations, start=1):
        recommendation_id = f"recommendation_{recommendation_index}"
        review_items.append(
            {
                "recommendation_id": recommendation_id,
                "title": recommendation.title,
                "action": recommendation.action,
                "metric_to_track": recommendation.metric_to_track,
                "caveat": recommendation.caveat,
                "evidence": [
                    {
                        "evidence_id": f"{recommendation_id}_evidence_{evidence_index}",
                        "analysis": evidence.analysis,
                        "field": evidence.field,
                        "value": evidence.value,
                        "explanation": evidence.explanation,
                    }
                    for evidence_index, evidence in enumerate(recommendation.evidence, start=1)
                ],
            }
        )

    # 复核只读取已经展示给模型的查询结果，不引入其他数据来源。
    if analyses:
        result_sources = analyses
    else:
        result_sources = [{"analysis": None, "summary": summary, "sql": sql, "columns": columns, "rows": rows}]
    review_input = {
        "question": question,
        "result_sources": result_sources,
        "recommendations_to_review": review_items,
    }
    review_prompt = (
        "你是第二位谨慎的数据分析复核员。请逐条复核 recommendations_to_review 中的每条建议，"
        "先把每条建议标题、行动、跟踪指标和风险提示中的事实主张拆成独立陈述，再逐条对照 result_sources，"
        "并在 claim_reviews 中给出每条陈述的判定和理由。还要逐条检查该建议下的每条 evidence，判断结果中的字段和值"
        "是否支持其解释；最后判断这些证据是否足以支撑建议的行动。行动本身是建议，不要求它作为事实出现在结果中，"
        "但不能把相关性说成因果，也不能依赖结果里没有的外部事实或推测。不要因为数值相同就默认建议成立，"
        "也不要补充新数据。只要任一事实主张或证据不支持，或行动缺少数据依据，就将该建议标为不支持。"
        "必须原样返回全部 recommendation_id 和 evidence_id，每个编号恰好一次；信息不足也标为 false。"
        '只返回 JSON：{"reviews":[{"recommendation_id":"...","supported":true,'
        '"claim_reviews":[{"statement":"...","supported":true,"reason":"..."}],'
        '"evidence_reviews":[{"evidence_id":"...","supported":true}]}]}。'
    )
    built_context = ContextBuilder(
        max_input_tokens=getattr(settings, "context_max_input_tokens", 12000),
        reserved_output_tokens=getattr(settings, "context_reserved_output_tokens", 2000),
    ).build(
        system_prompt=review_prompt,
        question="Review every recommendation and evidence item exactly once.",
        data_sources=[
            ContextSource(
                name="recommendation_review_payload",
                content=json.dumps(review_input, ensure_ascii=False, default=str),
                trust=TrustLevel.UNTRUSTED,
                priority=100,
                required=True,
                ref="insight.review",
                kind=ContextKind.TOOL,
                protected=True,
            )
        ],
    )
    gateway = get_model_gateway()
    structured_invoke = getattr(gateway, "ainvoke_structured", None)
    content: str | None = None
    if callable(structured_invoke):
        try:
            parsed, _model_result = await structured_invoke(
                built_context.messages,
                schema=InsightReviewOutput,
                prompt_version=INSIGHT_REVIEW_PROMPT_VERSION,
                operation="text2sql.insight_review",
            )
        except ModelGatewayError as exc:
            if exc.category is not ModelErrorCategory.CONFIG:
                return None
            trace_event("insight.review_structured_output_fallback", kind="model", reason=str(exc))
        else:
            content = parsed.model_dump_json(exclude_none=True)
    if content is None:
        try:
            model_result = await gateway.ainvoke_text(
                built_context.messages,
                prompt_version=INSIGHT_REVIEW_PROMPT_VERSION,
                operation="text2sql.insight_review",
            )
            content = model_result.content
        except ModelGatewayError:
            return None

    if not isinstance(content, str):
        return None
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    try:
        review = json.loads(content)
    except ValueError:
        return None
    if not isinstance(review, dict) or not isinstance(review.get("reviews"), list):
        return None

    expected_ids = {item["recommendation_id"] for item in review_items}
    seen_ids: set[str] = set()
    approved_ids: set[str] = set()
    for item in review["reviews"]:
        if not isinstance(item, dict):
            return None
        recommendation_id = item.get("recommendation_id")
        if (
            not isinstance(recommendation_id, str)
            or recommendation_id not in expected_ids
            or recommendation_id in seen_ids
        ):
            return None
        seen_ids.add(recommendation_id)

        recommendation = next(entry for entry in review_items if entry["recommendation_id"] == recommendation_id)
        evidence_reviews = item.get("evidence_reviews")
        if not isinstance(evidence_reviews, list):
            return None
        claim_reviews = item.get("claim_reviews")
        if not isinstance(claim_reviews, list) or not claim_reviews:
            return None
        claims_supported = True
        for claim_review in claim_reviews:
            if (
                not isinstance(claim_review, dict)
                or not isinstance(claim_review.get("statement"), str)
                or not claim_review["statement"].strip()
                or type(claim_review.get("supported")) is not bool
                or not isinstance(claim_review.get("reason"), str)
            ):
                return None
            claims_supported = claims_supported and claim_review["supported"]
        expected_evidence_ids = {evidence["evidence_id"] for evidence in recommendation["evidence"]}
        seen_evidence_ids: set[str] = set()
        evidence_supported = True
        for evidence_review in evidence_reviews:
            if not isinstance(evidence_review, dict):
                return None
            evidence_id = evidence_review.get("evidence_id")
            if (
                not isinstance(evidence_id, str)
                or evidence_id not in expected_evidence_ids
                or evidence_id in seen_evidence_ids
            ):
                return None
            if type(evidence_review.get("supported")) is not bool:
                return None
            seen_evidence_ids.add(evidence_id)
            evidence_supported = evidence_supported and evidence_review["supported"]
        if seen_evidence_ids != expected_evidence_ids or type(item.get("supported")) is not bool:
            return None
        if item["supported"] and evidence_supported and claims_supported:
            approved_ids.add(recommendation_id)

    if seen_ids != expected_ids:
        return None
    return approved_ids


def _review_failed(data_gaps: list[str]) -> BusinessInsights:
    """二次复核未能确认建议时，明确说明并隐藏所有建议。"""

    return BusinessInsights(
        status="insufficient_data",
        summary="建议与查询结果的二次核对未通过或未完成，因此不展示这些建议。",
        data_gaps=list(dict.fromkeys([*data_gaps, "请补充能直接支撑建议的数据后再分析。"]))[:5],
    )


def _same_value(left: Any, right: Any) -> bool:
    """宽松比较两个值：数值统一按十进制比较，其余退化为字符串比较。"""

    if left == right:
        return True
    # 数据库里金额可能是 Decimal/float，模型引用时可能是字符串，统一转数值比。
    if left is None or right is None:
        return False
    try:
        return Decimal(str(left)) == Decimal(str(right))
    except InvalidOperation:
        # 不能当数字时退回字符串比较，兼容文本类字段。
        return str(left) == str(right)


def _evidence_matches(evidence, columns, rows, analyses):
    """核对一条证据：字段必须真实存在于结果列，值必须能在结果行中找到。"""

    # 证据声明了所属分析项时，必须唯一命中该项，且字段和值都在其结果行里。
    if evidence.analysis:
        matches = [item for item in analyses if item.get("analysis") == evidence.analysis]
        return len(matches) == 1 and evidence.field in matches[0]["columns"] and any(
            evidence.field in row and _same_value(evidence.value, row[evidence.field])
            for row in matches[0]["rows"]
        )
    # 多项分析却没写明出处时无法定位来源，直接视为不合格；
    # 单一结果集时字段必须在输出列中，且至少有一行的值对得上。
    if len(analyses) > 1:
        return False
    return evidence.field in columns and any(
        evidence.field in row and _same_value(evidence.value, row[evidence.field]) for row in rows
    )
