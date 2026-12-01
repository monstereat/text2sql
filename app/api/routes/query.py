import json
import logging
import time
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes.sql_execution import execute_readonly_via_tool
from app.config import get_settings
from app.domain.query_registry import find_template, get_catalog
from app.domain.result_analysis import analyze_result, apply_chart_preference
from app.domain.schemas import (
    BusinessInsights,
    BusinessQuerySpec,
    QueryEvidence,
    QueryRequest,
    QueryResponse,
    QueryResultSet,
)
from app.domain.semantic_layer import get_semantic_catalog
from app.domain.semantic_validation import (
    infer_time_range_field,
    validate_result_shape,
    validate_sql_semantics,
)
from app.domain.sql_guard import SQLValidationError, validate_select
from app.harness.observability import (
    trace_event,
)
from app.harness.workflow import WorkflowRun, WorkflowState
from app.infrastructure.conversations import get_context, record_turn
from app.infrastructure.database import get_query_engine, get_schema
from app.infrastructure.history import record_query
from app.infrastructure.query_executor import UnsupportedDialectError
from app.workflows.insights import (
    conversation_requests_business_insights,
    generate_business_insights,
)
from app.workflows.text2sql import (
    PlannedQuery,
    QueryPlan,
    Text2SQLError,
    generate_plan,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/api/v1/query", response_model=QueryResponse)
async def query(request: QueryRequest) -> QueryResponse:
    """处理一次问数：读取上下文、生成查询方案、逐项检查和执行，再按需分析结果。"""
    # 记录开始时间，最后用它算出整次请求的耗时（毫秒）
    started = time.perf_counter()
    # 会话 ID 用来串联多轮对话：请求里带了就沿用，没带就生成一个随机的新 ID
    session_id = request.session_id or uuid4().hex
    workflow = WorkflowRun(name="text2sql.query")
    trace_event("workflow.started", kind="workflow", workflow=workflow.name, state=workflow.state.value)
    # 取出该会话此前的历史对话；追问时模型要靠它理解“上一个问题”这类指代
    previous_turns = get_context(session_id)
    trace_event(
        "query.received",
        kind="workflow",
        session_id=session_id,
        max_rows=request.max_rows,
        previous_turns=len(previous_turns),
    )
    # 把用户本次的问题写入会话历史
    record_turn(session_id, "user", request.question)
    # 下面三个变量先赋默认值：即使中途出错，except 分支也能拿到它们去记录历史
    generated_sql = ""  # 实际执行的 SQL，失败时用于记录
    mode = "ai"  # 查询方式："ai"=模型生成；"template"=命中预设模板
    template_name = None  # 命中预设模板时的模板名
    try:
        # 准备三样“原料”：数据库引擎（连接 + 方言）、缓存的表结构（Schema）、
        # 模板和指标口径放在同一目录对象；表字段来自下面的 Schema 快照。
        engine = get_query_engine()
        tables = get_schema()
        model_catalog = {**get_catalog(), **get_semantic_catalog()}
        # 预设查询只用于单轮问题的完全匹配；追问要带上前文条件，因此交给模型规划。
        template = find_template(request.question) if not previous_turns else None
        if template:
            # 命中预设模板：SQL 是人工预先写好并审核过的，不需要模型生成
            trace_event("query.route", kind="workflow", mode="template", template_name=template["name"])
            generated_sql = template["sql"]
            mode = "template"
            template_name = template["name"]
            # 把模板内容包装成和 AI 规划相同的 QueryPlan 结构，让后面流程统一处理
            plan = QueryPlan(
                action="execute",
                sql=generated_sql,
                query_spec=BusinessQuerySpec.model_validate(template.get("query_spec", {})),
            )
        else:
            # 没命中模板：交给模型规划，传入问题、实时表结构、指标/模板目录和历史对话。
            trace_event("query.route", kind="workflow", mode="ai")
            workflow.transition(WorkflowState.WAITING_MODEL)
            plan = await generate_plan(
                request.question,
                tables,
                engine.dialect.name,
                catalog=model_catalog,
                conversation=previous_turns,
            )

        # 模型觉得问题信息不足时，返回 action="clarify"，不查数据而是先反问用户
        if plan.action == "clarify":
            trace_event("query.plan_ready", kind="workflow", action="clarify")
            clarification = plan.clarification_question or "请补充必要的查询条件。"
            workflow.transition(WorkflowState.WAITING_USER)
            # 把反问写进会话历史后直接返回，本次请求到此结束
            # 补充反问道历史会话
            record_turn(session_id, "assistant", clarification)
            return QueryResponse(
                question=request.question,
                session_id=session_id,
                status="clarification_required",
                mode="ai",
                clarification_question=clarification,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )

        # 计划里可能有多项分析（复合问题拆分），先统一取出来
        planned_queries = plan.queries or []
        # 兼容旧格式：如果计划只有单个 sql 字段，手动包成单元素列表，
        # 让后面的代码统一按“列表”处理
        if not planned_queries and plan.sql:
            planned_queries = [
                # Compatibility for callers constructing QueryPlan directly.
                PlannedQuery(
                    question=request.question,
                    sql=plan.sql,
                    query_spec=plan.query_spec or BusinessQuerySpec(),
                )
            ]
        trace_event(
            "query.plan_ready",
            kind="workflow",
            action=plan.action,
            analysis_count=len(planned_queries),
        )
        # 项目约定：复合问题最多拆成 4 项分析，越界视为非法计划，直接报错
        if not 1 <= len(planned_queries) <= 4:
            raise Text2SQLError("查询计划必须包含 1 到 4 项分析。")
        generated_sql = planned_queries[0].sql  # 失败记录时默认展示第一项的 SQL
        settings = get_settings()
        # 返回行数上限：取“用户想要的行数”和“系统允许上限”中较小的，防止一次拉回过多数据
        row_limit = min(request.max_rows or settings.query_max_rows, settings.query_max_rows)
        result_sets = []  # 收集每一项分析的结果（成功或失败都会放进来）
        # 复合问题中的每项分析各自检查，修复预算来自 SQL_MAX_REPAIRS；某项失败时继续处理其余项。
        # 逐项执行：每项都经历“SQL 安全校验 → 只读执行 → 结果摘要”的完整流程
        for index, planned in enumerate(planned_queries):
            step_started = time.perf_counter()  # 单项自己的计时起点
            try:
                # 检查再执行：先校验 SQL 是否安全，再执行查询
                workflow.transition(WorkflowState.EXECUTING_TOOL)
                result_sets.append(await _execute_planned_query(
                    question=planned.question or request.question,
                    sql=planned.sql,
                    query_spec=planned.query_spec or BusinessQuerySpec(),
                    mode=mode,
                    template_name=template_name if len(planned_queries) == 1 else None,
                    engine=engine,
                    tables=tables,
                    model_catalog=model_catalog,
                    previous_turns=previous_turns,
                    row_limit=row_limit,
                ))
                trace_event(
                    "query.analysis_finished",
                    kind="workflow",
                    status="ok",
                    analysis_index=index,
                )
            # 单项失败不中断整体（允许部分成功）：记录失败原因后，把“失败项”也
            # 放进结果列表，前端能看到哪一项、为什么失败
            except (Text2SQLError, SQLValidationError, SQLAlchemyError, UnsupportedDialectError) as exc:
                # 规划/校验类错误可以把原因透出给用户；数据库错误只给笼统提示，避免暴露内部细节
                error = str(exc) if isinstance(exc, (Text2SQLError, SQLValidationError)) else "数据库查询失败，请检查生成 SQL 和数据库配置。"
                duration_ms = round((time.perf_counter() - step_started) * 1000)
                record_query(planned.question or request.question, planned.sql, False, duration_ms=duration_ms, error=error)
                result_sets.append(QueryResultSet(
                    question=planned.question or f"分析 {index + 1}",
                    status="failed",
                    sql=planned.sql,
                    mode=mode,
                    duration_ms=duration_ms,
                    error=error,
                ))
                trace_event(
                    "query.analysis_finished",
                    kind="workflow",
                    status="error",
                    analysis_index=index,
                    error_type=type(exc).__name__,
                )
        # 筛出所有执行成功的项；一项都没成功就没有继续的意义，把失败原因返回（HTTP 422）
        successful = [item for item in result_sets if item.status == "completed"]
        if not successful:
            workflow.transition(WorkflowState.FAILED)
            raise HTTPException(status_code=422, detail="；".join(item.error or "分析失败" for item in result_sets))

        # 只有拿到查询结果才生成经营建议；展示前检查引用的数据能否在结果中找到。
        insights = None  # 经营建议，默认没有
        # 判断用户是否在“要建议”（而不只是问数）：是的话才调用模型生成经营分析
        if conversation_requests_business_insights(request.question, previous_turns):
            workflow.transition(WorkflowState.ANALYZING)
            try:
                # 拼出完整问题：最近 5 轮用户提问 + 本次提问，让建议能结合上下文
                analysis_question = "\n".join(
                    [turn["content"] for turn in previous_turns if turn.get("role") == "user"][-5:]
                    + [request.question]
                )
                # 把“问题 + SQL + 结果摘要 + 行数据 + 表结构”一起交给模型生成建议
                # 生成经营建议
                insights = await generate_business_insights(
                    question=analysis_question,
                    sql="\n\n".join(f"-- {item.question}\n{item.sql}" for item in successful),
                    summary="\n".join(f"{item.question}: {item.summary}" for item in successful),
                    columns=list(dict.fromkeys(column for item in successful for column in item.columns)),
                    rows=[row for item in successful for row in item.rows],
                    schema=tables,
                    truncated=any(item.truncated for item in successful),
                    result_sets=[item.model_dump(mode="json") for item in successful],
                )
            except Text2SQLError as exc:
                # 建议生成失败不影响查询结果本身：标记为“不可用”并附上原因
                insights = BusinessInsights(status="unavailable", summary=str(exc))

        # 证据校验：建议里引用的每个数值，必须真的能在某项结果的“某行某列”里找到相同的值，
        # 对不上的证据直接剔除，防止模型“编造”依据
        for item in successful:
            if item.evidence:
                item.evidence.recommendation_evidence = [
                    evidence for recommendation in (insights.recommendations if insights else [])
                    for evidence in recommendation.evidence
                    if evidence.field in item.columns and any(
                        _same_evidence_value(evidence.value, row.get(evidence.field)) for row in item.rows
                    )
                ]
        # 对外主展示区用第一项成功结果；全部明细放在 result_sets 里
        first = successful[0]
        # 全部成功是 completed；只有部分成功是 partial（部分成功是项目允许的行为）
        status = "completed" if len(successful) == len(result_sets) else "partial"
        duration_ms = round((time.perf_counter() - started) * 1000)  # 整次请求总耗时
        # 把本轮各成功项的“摘要快照”（问题、结论、SQL、列名、前 5 行样例）序列化后
        # 写入会话历史；这样用户下一轮追问时，模型才知道上一轮查出了什么
        context = {
            "analyses": [{"question": item.question, "summary": item.summary, "sql": item.sql,
                          "columns": item.columns, "sample_rows": item.rows[:5],
                          "query_spec": item.evidence.query_spec.model_dump(mode="json") if item.evidence else {}}
                         for item in successful],
        }
        record_turn(
            session_id,
            "assistant",
            f"Previous result context: {json.dumps(context, ensure_ascii=False, default=str)}",
        )
        trace_event(
            "query.completed",
            kind="workflow",
            status=status,
            successful_analyses=len(successful),
            total_analyses=len(result_sets),
            insight_attached=bool(insights),
        )
        # 组装最终响应：主字段（sql/summary/chart/rows 等）取第一项成功结果，
        # 完整的多项结果放在 result_sets，前端按此渲染每个分析项
        workflow.transition(
            WorkflowState.COMPLETED if status == "completed" else WorkflowState.PARTIAL
        )
        return QueryResponse(
            question=request.question,
            session_id=session_id,
            status=status,
            sql=first.sql,
            mode=first.mode,
            template_name=first.template_name,
            summary=first.summary,
            chart=first.chart,
            columns=first.columns,
            rows=first.rows,
            row_count=first.row_count,
            truncated=first.truncated,
            duration_ms=duration_ms,
            insights=insights,
            evidence=first.evidence,
            result_sets=result_sets,
        )
    # 下面两个 except 是整个函数的兜底：查询没能成功走完主流程时的收尾处理
    # 情况一：模型规划失败，或 SQL 没通过安全校验 → HTTP 422（请求本身的问题）
    except (Text2SQLError, SQLValidationError) as exc:
        duration_ms = round((time.perf_counter() - started) * 1000)
        workflow.transition(WorkflowState.FAILED)
        # 记录这次失败的查询（写入查询历史），再把错误转成 HTTP 422 返回
        trace_event("query.failed", kind="workflow", status="error", error_type=type(exc).__name__)
        record_query(
            request.question,
            generated_sql,
            False,
            duration_ms=duration_ms,
            error=str(exc),
        )
        record_turn(session_id, "assistant", f"查询未执行：{exc}")
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # 情况二：数据库执行报错（连接失败、SQL 在库里跑不通等）→ HTTP 400，只给笼统提示
    except (SQLAlchemyError, UnsupportedDialectError) as exc:
        duration_ms = round((time.perf_counter() - started) * 1000)
        workflow.transition(WorkflowState.FAILED)
        # 同样先记录失败的查询，再转成 HTTP 400 返回
        trace_event("query.failed", kind="workflow", status="error", error_type=type(exc).__name__)
        record_query(
            request.question,
            generated_sql,
            False,
            duration_ms=duration_ms,
            error="数据库查询失败。",
        )
        record_turn(session_id, "assistant", "查询执行失败，请调整查询条件后重试。")
        raise HTTPException(
            status_code=400,
            detail="数据库查询失败，请检查生成 SQL 和数据库配置。",
        ) from exc


async def _execute_planned_query(*, question, sql, query_spec, mode, template_name, engine,
                                 tables, model_catalog, previous_turns, row_limit):
    """按顺序检查 SQL、核对查询要求、在预算内修复、只读执行并检查结果列。

    每项 AI 分析共享同一修复预算；预设查询出错时不会自动修复。
    """
    started = time.perf_counter()
    settings = get_settings()
    # 业务意图要求时间范围但没指明字段时，从 SQL 引用的真实源表推断日期字段，
    # 避免虚构数据库里不存在的列
    if query_spec.time_range and not query_spec.time_range.field:
        query_spec.time_range.field = infer_time_range_field(sql, engine.dialect.name, tables)
    repair_attempts = 0

    # 内部函数：对候选 SQL 跑语义校验，返回逐项检查结果（通过/未通过 + 原因）
    def check_semantics(candidate):
        return validate_sql_semantics(candidate, query_spec, engine.dialect.name, tables, model_catalog)

    # 内部函数：一次有界修复——把失败 SQL 和原因交回模型重新生成；
    # 修复结果重新经过安全与语义校验；语义失败时可继续消耗剩余预算。
    async def repair(candidate, failure):
        nonlocal repair_attempts
        while repair_attempts < settings.sql_max_repairs:
            repair_attempts += 1
            repaired = await generate_plan(
                question, tables, engine.dialect.name, catalog=model_catalog,
                conversation=previous_turns,
                repair_context={"sql": candidate, "error": failure, "query_spec": query_spec.model_dump_json()},
            )
            repaired_sql = repaired.sql
            if repaired.action != "execute" or not repaired_sql:
                raise Text2SQLError(repaired.clarification_question or "SQL 修复未返回查询。")
            if query_spec.time_range and not query_spec.time_range.field:
                query_spec.time_range.field = infer_time_range_field(repaired_sql, engine.dialect.name, tables)
            safe = validate_select(repaired_sql, engine.dialect.name, row_limit)
            checks = check_semantics(safe)
            errors = [check.detail for check in checks if not check.passed]
            if not errors:
                return safe, checks
            candidate = safe
            failure = "修复后的 SQL 仍未通过语义校验：" + "；".join(errors)
        raise Text2SQLError(failure)

    # 检查是否安全
    # 第一轮主流程：AST 安全校验（只读 SELECT、行数上限）→ 语义校验
    safe_sql = validate_select(sql, engine.dialect.name, row_limit)
    semantic_checks = check_semantics(safe_sql)
    semantic_errors = [check.detail for check in semantic_checks if not check.passed]
    while semantic_errors:
        # 预设模板是人工审核过的 SQL，失败即失败，不自动修复
        if mode == "template":
            raise Text2SQLError("查询模板未通过语义校验：" + "；".join(semantic_errors))
        if repair_attempts >= settings.sql_max_repairs:
            raise Text2SQLError("SQL 修复次数已达上限：" + "；".join(semantic_errors))
        safe_sql, semantic_checks = await repair(safe_sql, "语义校验失败：" + "；".join(semantic_errors))
        semantic_errors = [check.detail for check in semantic_checks if not check.passed]
    try:
        # 在只读连接上执行，带执行超时和行数限制
        columns, rows, truncated = execute_readonly_via_tool(
            engine, safe_sql, row_limit, settings.query_timeout_seconds
        )
    except SQLAlchemyError as exc:
        # 数据库执行失败时消耗共享修复预算；模板查询不自动修复
        if mode == "template" or repair_attempts >= settings.sql_max_repairs:
            raise
        safe_sql, semantic_checks = await repair(
            safe_sql, "数据库执行失败：" + str(getattr(exc, "orig", exc))[:500]
        )
        columns, rows, truncated = execute_readonly_via_tool(
            engine, safe_sql, row_limit, settings.query_timeout_seconds
        )
    # 第三道校验：实际返回的列要覆盖业务意图要求的指标/维度字段
    result_checks = validate_result_shape(query_spec, columns, safe_sql, engine.dialect.name)
    result_errors = [check.detail for check in result_checks if not check.passed]
    while result_errors and mode != "template" and repair_attempts < settings.sql_max_repairs:
        # 结果结构不符时消耗共享修复预算，修完重新执行并检查结果列
        safe_sql, semantic_checks = await repair(safe_sql, "结果结构校验失败：" + "；".join(result_errors))
        columns, rows, truncated = execute_readonly_via_tool(
            engine, safe_sql, row_limit, settings.query_timeout_seconds
        )
        result_checks = validate_result_shape(query_spec, columns, safe_sql, engine.dialect.name)
        result_errors = [check.detail for check in result_checks if not check.passed]
    if result_errors:
        raise Text2SQLError("查询结果未包含计划字段：" + "；".join(result_errors))
    # 根据行列数据自动生成结果摘要和图表类型，再按用户指定的图表类型覆盖
    summary, chart = analyze_result(rows, columns)
    summary, chart = apply_chart_preference(question, summary, chart)
    # 证据链：固化业务意图、全部校验结果、指标口径定义和实际执行的 SQL，供前端展示
    evidence = QueryEvidence(
        query_spec=query_spec,
        semantic_checks=[*semantic_checks, *result_checks],
        metric_definitions=_metric_evidence(query_spec, model_catalog),
        sql=safe_sql, result_summary=summary, result_count=len(rows), truncated=truncated,
    )
    # 记录一次成功的查询到历史，再组装单条分析结果返回给调用方
    duration_ms = round((time.perf_counter() - started) * 1000)
    record_query(question, safe_sql, True, len(rows), duration_ms)
    return QueryResultSet(
        question=question, sql=safe_sql, mode=mode, template_name=template_name,
        summary=summary, chart=chart, columns=columns, rows=rows, row_count=len(rows),
        truncated=truncated, duration_ms=duration_ms, evidence=evidence,
    )


def _same_evidence_value(left, right):
    """判断证据值与结果值是否等值：经营建议引用的数值必须能在真实结果里找到。"""
    if left == right:
        return True
    # 直接比较不等时尝试数值比较，兼容 "100" 与 100、Decimal 与 float 这类情况
    try:
        return float(left) == float(right)
    except (TypeError, ValueError):
        # 无法转成数字时退化为字符串比较
        return str(left) == str(right)


def _metric_evidence(query_spec: BusinessQuerySpec, catalog: dict) -> list[dict[str, str]]:
    """从唯一指标目录找出本次查询各指标的定义，作为证据链的一部分。"""
    candidates = catalog.get("metrics", [])
    definitions = []
    for requested in query_spec.metrics:
        # 按指标名在候选列表中找定义；目录里没有的指标直接跳过
        metric = next((item for item in candidates if item.get("name") == requested), None)
        if metric:
            definitions.append({
                "name": requested,
                "definition": str(metric.get("definition", metric.get("description", ""))),
                "expression": str(metric.get("expression", "")),
            })
    return definitions
