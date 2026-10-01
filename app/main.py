import json
import re
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

import sqlglot
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.conversations import get_context, record_turn
from app.database import get_query_engine, get_schema
from app.excel_export import create_workbook
from app.history import get_history, record_query
from app.insights import conversation_requests_business_insights, generate_business_insights
from app.query_executor import UnsupportedDialectError, execute_readonly
from app.query_registry import find_template, get_catalog
from app.result_analysis import analyze_result, apply_chart_preference
from app.saved_views import SavedViewNotFound, create_view, get_view, list_views
from app.schemas import (
    BusinessInsights,
    BusinessQuerySpec,
    ExcelExportRequest,
    QueryEvidence,
    QueryRequest,
    QueryResponse,
    QueryResultSet,
    SavedViewAskRequest,
    SavedViewCreate,
    SavedViewDateRange,
    SavedViewFilter,
    SavedViewFilterDSL,
    SavedViewFilterField,
    SavedViewFilterPreviewRequest,
    SavedViewRunRequest,
    SavedViewRunResponse,
    SavedViewSummary,
)
from app.semantic_layer import get_semantic_catalog, get_semantic_context
from app.semantic_validation import (
    infer_time_range_field,
    validate_result_shape,
    validate_sql_semantics,
)
from app.sql_guard import SQLValidationError, validate_select
from app.text2sql import (
    PlannedQuery,
    QueryPlan,
    Text2SQLError,
    generate_plan,
    generate_saved_view_filter_fields,
    generate_saved_view_filter_values,
)

app = FastAPI(title="Text2SQL API", version="0.2.0")
FRONTEND_PATH = Path(__file__).parent / "static" / "index.html"


@app.get("/", include_in_schema=False)
def frontend() -> FileResponse:
    return FileResponse(FRONTEND_PATH)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/api/v1/export/xlsx")
def export_xlsx(request: ExcelExportRequest) -> Response:
    workbook = create_workbook([sheet.model_dump() for sheet in request.sheets])
    return Response(
        content=workbook,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="text2sql-results.xlsx"'},
    )


@app.get("/api/v1/schema")
def schema() -> dict:
    try:
        return {"tables": get_schema()}
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503, detail="无法读取数据库 Schema，请检查数据库连接。"
        ) from exc


@app.get("/api/v1/catalog")
def catalog() -> dict:
    return {"registry": get_catalog(), "semantic": get_semantic_catalog()}


@app.get("/api/v1/saved-views", response_model=list[SavedViewSummary])
def saved_views() -> list[dict]:
    return [
        {key: item[key] for key in ("id", "name", "question", "columns", "created_at")}
        for item in list_views()
    ]


@app.post("/api/v1/saved-views", response_model=SavedViewSummary)
async def create_saved_view(request: SavedViewCreate) -> dict:
    engine = get_query_engine()
    settings = get_settings()
    try:
        safe_sql, columns, kinds = _validated_saved_view_query(request, engine, settings)
        filter_description = (request.filter_description or "").strip()
        if request.filter_dsl:
            filter_dsl = _validate_confirmed_filter_dsl(
                request.filter_dsl, columns, kinds, safe_sql, engine.dialect.name, get_schema()
            )
        elif filter_description:
            filter_dsl = await _compile_filter_dsl(
                filter_description, request.question, columns, kinds
            )
        else:
            filter_dsl = _default_filter_dsl(columns, kinds)
        view = create_view(
            name=request.name,
            question=request.question,
            sql=safe_sql,
            query_spec=request.query_spec.model_dump(mode="json"),
            columns=columns,
            column_kinds=kinds,
            filter_description=filter_description,
            filter_dsl=filter_dsl.model_dump(mode="json"),
        )
    except SQLValidationError as exc:
        raise HTTPException(status_code=422, detail=f"查询安全校验失败，不能保存：{exc}") from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=400, detail="查询执行失败，无法保存该视图。") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Text2SQLError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {key: view[key] for key in ("id", "name", "question", "columns", "created_at")}


@app.post("/api/v1/saved-views/filter-preview")
async def preview_saved_view_filters(request: SavedViewFilterPreviewRequest) -> dict:
    engine = get_query_engine()
    settings = get_settings()
    try:
        _, columns, kinds = _validated_saved_view_query(request, engine, settings)
        filter_dsl = await _compile_filter_dsl(
            request.filter_description.strip(), request.question, columns, kinds
        )
    except SQLValidationError as exc:
        raise HTTPException(status_code=422, detail=f"查询安全校验失败，不能预览：{exc}") from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=400, detail="查询执行失败，无法预览筛选配置。") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Text2SQLError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"columns": columns, "filter_dsl": filter_dsl.model_dump(mode="json")}


@app.post(
    "/api/v1/saved-views/{view_id}/run", response_model=SavedViewRunResponse
)
def run_saved_view(view_id: str, request: SavedViewRunRequest) -> SavedViewRunResponse:
    try:
        view = get_view(view_id)
    except SavedViewNotFound as exc:
        raise HTTPException(status_code=404, detail="常用视图不存在。") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    started = time.perf_counter()
    engine = get_query_engine()
    settings = get_settings()
    tables = get_schema()
    model_catalog = {"registry": get_catalog(), "semantic": get_semantic_catalog()}
    query_spec = BusinessQuerySpec.model_validate(view["query_spec"])
    filter_dsl = _saved_view_filter_dsl(view, engine.dialect.name, tables)
    row_limit = min(settings.query_max_rows, 1000)
    try:
        safe_sql = _saved_view_base_sql(view["sql"], query_spec, engine.dialect.name, row_limit)
        checks = validate_sql_semantics(safe_sql, query_spec, engine.dialect.name, tables, model_catalog)
        errors = [check.detail for check in checks if not check.passed]
        if errors:
            raise HTTPException(status_code=422, detail="已保存查询未通过当前语义校验：" + "；".join(errors))
        if not set(view["columns"]).issubset(set(view.get("column_kinds", {}))):
            raise HTTPException(status_code=422, detail="常用视图字段信息无效，请重新保存该视图。")
        source, where_sql, parameters = _saved_view_source(view, request, engine, filter_dsl)
        count_sql = validate_select(
            f"SELECT COUNT(*) AS total {source}{where_sql}", engine.dialect.name, 1
        )
        _, count_rows, _ = execute_readonly(
            engine, count_sql, 1, settings.query_timeout_seconds, parameters
        )
        total = int(count_rows[0]["total"]) if count_rows else 0
        quoted_alias = engine.dialect.identifier_preparer.quote_identifier("saved_view")
        sort_sql = ""
        if request.sort_by:
            if request.sort_by not in filter_dsl.sort_fields:
                raise HTTPException(status_code=422, detail="排序字段不在查询结果中。")
            sort_field = engine.dialect.identifier_preparer.quote_identifier(request.sort_by)
            sort_sql = f" ORDER BY {quoted_alias}.{sort_field} {request.sort_direction.upper()}"
        offset = (request.page - 1) * request.page_size
        page_sql = (
            f"SELECT {quoted_alias}.* {source}{where_sql}{sort_sql} "
            f"LIMIT {request.page_size + 1} OFFSET {offset}"
        )
        safe_page_sql = validate_select(page_sql, engine.dialect.name, request.page_size + 1)
        columns, rows, truncated = execute_readonly(
            engine, safe_page_sql, request.page_size, settings.query_timeout_seconds, parameters
        )
    except (SQLAlchemyError, UnsupportedDialectError) as exc:
        raise HTTPException(status_code=400, detail="常用视图查询失败，请检查数据库状态。") from exc
    except (SQLValidationError, ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=f"常用视图配置无效：{exc}") from exc
    return SavedViewRunResponse(
        id=view["id"],
        name=view["name"],
        question=view["question"],
        columns=columns,
        date_columns=[
            item.field for item in (*filter_dsl.filters, *filter_dsl.source_filters)
            if item.kind == "date"
        ],
        filter_dsl=filter_dsl,
        rows=rows,
        total=total,
        page=request.page,
        page_size=request.page_size,
        truncated=truncated,
        duration_ms=round((time.perf_counter() - started) * 1000),
    )


@app.post("/api/v1/saved-views/{view_id}/ask")
async def ask_saved_view(view_id: str, request: SavedViewAskRequest) -> dict:
    try:
        view = get_view(view_id)
    except SavedViewNotFound as exc:
        raise HTTPException(status_code=404, detail="常用视图不存在。") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    try:
        engine = get_query_engine()
        filter_dsl = _saved_view_filter_dsl(view, engine.dialect.name, get_schema())
        parsed = await generate_saved_view_filter_values(
            request.question,
            [
                {**item.model_dump(mode="json"), "scope": scope}
                for scope, items in (("result", filter_dsl.filters), ("source", filter_dsl.source_filters))
                for item in items
            ],
        )
        filters, date_ranges, search = _compile_saved_view_filter_values(parsed, filter_dsl)
        run_request = SavedViewRunRequest(
            search=search,
            filters=filters,
            date_ranges=date_ranges,
            sort_by=request.sort_by,
            sort_direction=request.sort_direction,
            page=1,
            page_size=request.page_size,
        )
    except Text2SQLError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    result = run_saved_view(view_id, run_request)
    return {
        **result.model_dump(mode="json"),
        "applied_question": request.question,
        "applied_filters": [item.model_dump(mode="json") for item in filters],
        "applied_date_ranges": [item.model_dump(mode="json") for item in date_ranges],
        "search": search,
    }


@app.post("/api/v1/query", response_model=QueryResponse)
async def query(request: QueryRequest) -> QueryResponse:
    started = time.perf_counter()
    session_id = request.session_id or uuid4().hex
    previous_turns = get_context(session_id)
    record_turn(session_id, "user", request.question)
    generated_sql = ""
    mode = "ai"
    template_name = None
    try:
        engine = get_query_engine()
        tables = get_schema()
        model_catalog = {"registry": get_catalog(), "semantic": get_semantic_catalog()}
        template = find_template(request.question) if not previous_turns else None
        if template:
            generated_sql = template["sql"]
            mode = "template"
            template_name = template["name"]
            plan = QueryPlan(
                action="execute",
                sql=generated_sql,
                query_spec=BusinessQuerySpec.model_validate(template.get("query_spec", {})),
            )
        else:
            plan = await generate_plan(
                request.question,
                tables,
                engine.dialect.name,
                catalog=model_catalog,
                semantic_context=get_semantic_context(),
                conversation=previous_turns,
            )

        if plan.action == "clarify":
            clarification = plan.clarification_question or "请补充必要的查询条件。"
            record_turn(session_id, "assistant", clarification)
            return QueryResponse(
                question=request.question,
                session_id=session_id,
                status="clarification_required",
                mode="ai",
                clarification_question=clarification,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )

        planned_queries = plan.queries or []
        if not planned_queries and plan.sql:
            planned_queries = [
                # Compatibility for callers constructing QueryPlan directly.
                PlannedQuery(
                    question=request.question,
                    sql=plan.sql,
                    query_spec=plan.query_spec or BusinessQuerySpec(),
                )
            ]
        if not 1 <= len(planned_queries) <= 4:
            raise Text2SQLError("查询计划必须包含 1 到 4 项分析。")
        generated_sql = planned_queries[0].sql
        settings = get_settings()
        row_limit = min(request.max_rows or settings.query_max_rows, settings.query_max_rows)
        result_sets = []
        for index, planned in enumerate(planned_queries):
            step_started = time.perf_counter()
            try:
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
            except (Text2SQLError, SQLValidationError, SQLAlchemyError, UnsupportedDialectError) as exc:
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
        successful = [item for item in result_sets if item.status == "completed"]
        if not successful:
            raise HTTPException(status_code=422, detail="；".join(item.error or "分析失败" for item in result_sets))

        insights = None
        if conversation_requests_business_insights(request.question, previous_turns):
            try:
                analysis_question = "\n".join(
                    [turn["content"] for turn in previous_turns if turn.get("role") == "user"][-5:]
                    + [request.question]
                )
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
                insights = BusinessInsights(status="unavailable", summary=str(exc))

        for item in successful:
            if item.evidence:
                item.evidence.recommendation_evidence = [
                    evidence for recommendation in (insights.recommendations if insights else [])
                    for evidence in recommendation.evidence
                    if evidence.field in item.columns and any(
                        _same_evidence_value(evidence.value, row.get(evidence.field)) for row in item.rows
                    )
                ]
        first = successful[0]
        status = "completed" if len(successful) == len(result_sets) else "partial"
        duration_ms = round((time.perf_counter() - started) * 1000)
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
    except (Text2SQLError, SQLValidationError) as exc:
        duration_ms = round((time.perf_counter() - started) * 1000)
        record_query(
            request.question,
            generated_sql,
            False,
            duration_ms=duration_ms,
            error=str(exc),
        )
        record_turn(session_id, "assistant", f"查询未执行：{exc}")
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (SQLAlchemyError, UnsupportedDialectError) as exc:
        duration_ms = round((time.perf_counter() - started) * 1000)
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
    started = time.perf_counter()
    settings = get_settings()
    if query_spec.time_range and not query_spec.time_range.field:
        query_spec.time_range.field = infer_time_range_field(sql, engine.dialect.name, tables)
    repair_attempted = False

    def check_semantics(candidate):
        return validate_sql_semantics(candidate, query_spec, engine.dialect.name, tables, model_catalog)

    async def repair(candidate, failure):
        nonlocal repair_attempted
        repair_attempted = True
        repaired = await generate_plan(
            question, tables, engine.dialect.name, catalog=model_catalog,
            semantic_context=get_semantic_context(), conversation=previous_turns,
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
        if errors:
            raise Text2SQLError("修复后的 SQL 仍未通过语义校验：" + "；".join(errors))
        return safe, checks

    safe_sql = validate_select(sql, engine.dialect.name, row_limit)
    semantic_checks = check_semantics(safe_sql)
    semantic_errors = [check.detail for check in semantic_checks if not check.passed]
    if semantic_errors:
        if mode == "template":
            raise Text2SQLError("查询模板未通过语义校验：" + "；".join(semantic_errors))
        safe_sql, semantic_checks = await repair(safe_sql, "语义校验失败：" + "；".join(semantic_errors))
    try:
        columns, rows, truncated = execute_readonly(engine, safe_sql, row_limit, settings.query_timeout_seconds)
    except SQLAlchemyError as exc:
        if mode == "template" or repair_attempted:
            raise
        safe_sql, semantic_checks = await repair(
            safe_sql, "数据库执行失败：" + str(getattr(exc, "orig", exc))[:500]
        )
        columns, rows, truncated = execute_readonly(engine, safe_sql, row_limit, settings.query_timeout_seconds)
    result_checks = validate_result_shape(query_spec, columns, safe_sql, engine.dialect.name)
    result_errors = [check.detail for check in result_checks if not check.passed]
    if result_errors and mode != "template" and not repair_attempted:
        safe_sql, semantic_checks = await repair(safe_sql, "结果结构校验失败：" + "；".join(result_errors))
        columns, rows, truncated = execute_readonly(engine, safe_sql, row_limit, settings.query_timeout_seconds)
        result_checks = validate_result_shape(query_spec, columns, safe_sql, engine.dialect.name)
        result_errors = [check.detail for check in result_checks if not check.passed]
    if result_errors:
        raise Text2SQLError("查询结果未包含计划字段：" + "；".join(result_errors))
    summary, chart = analyze_result(rows, columns)
    summary, chart = apply_chart_preference(question, summary, chart)
    evidence = QueryEvidence(
        query_spec=query_spec,
        semantic_checks=[*semantic_checks, *result_checks],
        metric_definitions=_metric_evidence(query_spec, model_catalog),
        sql=safe_sql, result_summary=summary, result_count=len(rows), truncated=truncated,
    )
    duration_ms = round((time.perf_counter() - started) * 1000)
    record_query(question, safe_sql, True, len(rows), duration_ms)
    return QueryResultSet(
        question=question, sql=safe_sql, mode=mode, template_name=template_name,
        summary=summary, chart=chart, columns=columns, rows=rows, row_count=len(rows),
        truncated=truncated, duration_ms=duration_ms, evidence=evidence,
    )


def _same_evidence_value(left, right):
    if left == right:
        return True
    try:
        return float(left) == float(right)
    except (TypeError, ValueError):
        return str(left) == str(right)


def _saved_view_base_sql(sql, query_spec, dialect, max_rows):
    safe_sql = validate_select(sql, dialect, max_rows)
    if query_spec.limit is None:
        query = sqlglot.parse_one(safe_sql, read=dialect)
        limit = query.args.get("limit")
        if limit is not None:
            expression = limit.expression
            if (
                isinstance(expression, sqlglot.exp.Literal)
                and expression.is_number
                and int(expression.this) == max_rows
            ):
                query.set("limit", None)
                safe_sql = query.sql(dialect=dialect)
    return safe_sql


def _column_kinds(columns, rows):
    kinds = {}
    for column in columns:
        values = [row.get(column) for row in rows if row.get(column) is not None]
        if not values:
            kinds[column] = "date" if re.search(
                r"(?:created|updated|create|update)[_ ]?(?:at|time|date)|创建时间|更新时间",
                column,
                re.IGNORECASE,
            ) else "text"
        elif all(isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) for value in values):
            kinds[column] = "number"
        elif all(isinstance(value, (date, datetime)) for value in values) or all(
            isinstance(value, str)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T].*)?", value)
            for value in values
        ):
            kinds[column] = "date"
        elif all(isinstance(value, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", value) for value in values):
            kinds[column] = "number"
        else:
            kinds[column] = "text"
    return kinds


def _validated_saved_view_query(request, engine, settings):
    safe_sql = _saved_view_base_sql(
        request.sql, request.query_spec, engine.dialect.name, settings.query_max_rows
    )
    checks = validate_sql_semantics(
        safe_sql,
        request.query_spec,
        engine.dialect.name,
        get_schema(),
        {"registry": get_catalog(), "semantic": get_semantic_catalog()},
    )
    errors = [check.detail for check in checks if not check.passed]
    if errors:
        raise HTTPException(
            status_code=422,
            detail="查询未通过语义校验，不能保存：" + "；".join(errors),
        )
    columns, rows, _ = execute_readonly(
        engine,
        validate_select(safe_sql, engine.dialect.name, settings.query_max_rows),
        settings.query_max_rows,
        settings.query_timeout_seconds,
    )
    result_checks = validate_result_shape(
        request.query_spec, columns, safe_sql, engine.dialect.name
    )
    result_errors = [check.detail for check in result_checks if not check.passed]
    if result_errors:
        raise HTTPException(
            status_code=422,
            detail="查询结果不符合业务意图，不能保存：" + "；".join(result_errors),
        )
    if len(columns) != len(set(columns)):
        raise HTTPException(status_code=422, detail="查询结果存在重名字段，请先调整查询列别名。")
    return safe_sql, columns, _column_kinds(columns, rows)


async def _compile_filter_dsl(description, question, columns, kinds):
    parsed = await generate_saved_view_filter_fields(description, question, columns, kinds)
    unmatched = parsed.get("unmatched", [])
    raw_filters = parsed.get("filters", [])
    if not isinstance(unmatched, list) or not isinstance(raw_filters, list):
        raise HTTPException(status_code=422, detail="筛选配置解析结果格式无效，请调整描述后重试。")
    if unmatched:
        names = "、".join(str(name) for name in unmatched[:8])
        raise HTTPException(
            status_code=422,
            detail=f"这些筛选字段未包含在查询结果中：{names}。请先让查询结果返回对应字段。",
        )
    filter_fields = []
    seen_fields = set()
    for item in raw_filters:
        if not isinstance(item, dict):
            raise HTTPException(status_code=422, detail="筛选配置解析结果格式无效，请调整描述后重试。")
        field = item.get("field")
        if field not in columns:
            raise HTTPException(
                status_code=422,
                detail=f"筛选字段不在查询结果中：{field}。可筛字段只能来自查询输出列。",
            )
        if field in seen_fields:
            continue
        seen_fields.add(field)
        kind = kinds.get(field, "text")
        operators = _filter_operators(kind)
        label = item.get("label")
        filter_fields.append({
            "field": field,
            "label": label.strip()[:40] if isinstance(label, str) and label.strip() else field,
            "kind": kind,
            "operators": operators,
        })
    if not filter_fields:
        raise HTTPException(status_code=422, detail="没有从描述中识别出可筛选字段，请换一种说法。")
    if len(filter_fields) > 12:
        raise HTTPException(status_code=422, detail="一个标签最多配置 12 个筛选字段。")
    return SavedViewFilterDSL(filters=filter_fields, sort_fields=columns)


def _compile_saved_view_filter_values(parsed, filter_dsl):
    raw_filters = parsed.get("filters", [])
    raw_date_ranges = parsed.get("date_ranges", [])
    raw_search = parsed.get("search")
    clarification = parsed.get("clarification")
    if not isinstance(raw_filters, list) or not isinstance(raw_date_ranges, list):
        raise TypeError("自然语言筛选解析结果格式无效，请调整说法后重试。")

    definitions = {
        item.field: item
        for item in (*filter_dsl.filters, *filter_dsl.source_filters)
    }
    filters = []
    for item in raw_filters:
        if not isinstance(item, dict):
            raise TypeError("自然语言筛选解析结果格式无效，请调整说法后重试。")
        field = item.get("field")
        operator = item.get("operator")
        definition = definitions.get(field)
        if not definition:
            raise ValueError(f"字段不属于当前表格可筛范围：{field}")
        if definition.kind == "date" or operator not in definition.operators:
            raise ValueError(f"当前表格不支持该筛选条件：{definition.label}")
        value = item.get("value")
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise TypeError(f"筛选值无效：{definition.label}")
        value = str(value).strip()
        if not value or len(value) > 500:
            raise ValueError(f"筛选值无效：{definition.label}")
        if definition.kind == "number":
            value = str(_parse_decimal_filter(value))
        filters.append(SavedViewFilter(field=field, operator=operator, value=value))

    date_ranges = []
    for item in raw_date_ranges:
        if not isinstance(item, dict):
            raise TypeError("自然语言日期筛选解析结果格式无效。")
        field = item.get("field")
        definition = definitions.get(field)
        if not definition or definition.kind != "date" or "between" not in definition.operators:
            raise ValueError(f"日期字段不属于当前表格可筛范围：{field}")
        date_ranges.append(SavedViewDateRange(
            field=field,
            start=item.get("start"),
            end=item.get("end"),
        ))

    if raw_search is not None and not isinstance(raw_search, str):
        raise ValueError("全文检索词格式无效。")
    search = raw_search.strip() if isinstance(raw_search, str) else None
    if search and len(search) > 200:
        raise ValueError("全文检索词不能超过 200 个字符。")
    if not filters and not date_ranges and not search:
        message = clarification.strip() if isinstance(clarification, str) else ""
        raise ValueError(message or "没有识别到当前表格支持的筛选条件，请明确字段和值。")
    if len(filters) > 12 or len(date_ranges) > 12:
        raise ValueError("一次自然语言筛选最多支持 12 个筛选条件。")
    return filters, date_ranges, search or None


def _filter_operators(kind):
    return {
        "date": ["between"],
        "number": ["equals", "gte", "lte"],
        "text": ["contains", "equals"],
    }[kind]


def _default_filter_dsl(columns, kinds):
    return SavedViewFilterDSL(
        filters=[
            {"field": field, "label": field, "kind": kinds.get(field, "text"), "operators": _filter_operators(kinds.get(field, "text"))}
            for field in columns[:12]
        ],
        sort_fields=columns,
    )


def _validate_confirmed_filter_dsl(filter_dsl, columns, kinds, sql, dialect, schema):
    filter_dsl = SavedViewFilterDSL.model_validate(filter_dsl)
    if not filter_dsl.filters:
        raise HTTPException(status_code=422, detail="筛选 DSL 至少需要配置一个筛选字段。")
    seen_fields = set()
    for item in filter_dsl.filters:
        if item.field not in columns:
            raise HTTPException(status_code=422, detail=f"筛选字段不在查询结果中：{item.field}。")
        if item.field in seen_fields:
            raise HTTPException(status_code=422, detail=f"筛选 DSL 字段重复：{item.field}。")
        seen_fields.add(item.field)
        kind = kinds.get(item.field, "text")
        if item.kind != kind or set(item.operators) != set(_filter_operators(kind)):
            raise HTTPException(status_code=422, detail=f"筛选 DSL 字段类型或操作符无效：{item.field}。")
    if not set(filter_dsl.sort_fields).issubset(columns):
        raise HTTPException(status_code=422, detail="DSL 排序字段不在查询结果中。")
    if filter_dsl.source_filters:
        raise HTTPException(status_code=422, detail="源表日期筛选字段由数据库 Schema 和查询源表自动发现，无需写入标签 DSL。")
    return filter_dsl


def _saved_view_filter_dsl(view, dialect, schema):
    raw_dsl = view.get("filter_dsl")
    if not raw_dsl:
        raw_filters = []
        for field in view["columns"][:12]:
            kind = view.get("column_kinds", {}).get(field, "text")
            operators = _filter_operators(kind)
            raw_filters.append({"field": field, "label": field, "kind": kind, "operators": operators})
        raw_dsl = {
            "version": 1,
            "filters": raw_filters,
            "source_filters": [],
            "sort_fields": view["columns"],
        }
    filter_dsl = SavedViewFilterDSL.model_validate(raw_dsl)
    kinds = view.get("column_kinds", {})
    for item in filter_dsl.filters:
        if item.field not in view["columns"]:
            raise ValueError(f"DSL 筛选字段不在查询结果中：{item.field}")
        if item.kind != kinds.get(item.field, "text"):
            raise ValueError(f"DSL 字段类型与查询结果不一致：{item.field}")
        allowed_operators = {
            "text": {"contains", "equals"},
            "number": {"equals", "gte", "lte"},
            "date": {"between"},
        }[item.kind]
        if not item.operators or not set(item.operators).issubset(allowed_operators):
            raise ValueError(f"DSL 筛选操作符无效：{item.field}")
    if not set(filter_dsl.sort_fields).issubset(view["columns"]):
        raise ValueError("DSL 排序字段不在查询结果中。")
    source_filters = _discover_source_date_filters(
        view["sql"], dialect, schema
    )
    output_fields = {item.field.casefold() for item in filter_dsl.filters}
    source_filters = [
        item for item in source_filters
        if item.field.rsplit(".", 1)[-1].casefold() not in output_fields
    ]
    return filter_dsl.model_copy(update={"source_filters": source_filters})


def _discover_source_date_filters(sql, dialect, schema):
    """Build source date filters from tables used by the saved query and live schema."""
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.ParseError as exc:
        raise ValueError("查询 SQL 无法解析，不能发现源表日期字段。") from exc

    referenced_tables = {
        table.name.casefold()
        for table in query.find_all(sqlglot.exp.Table)
        if table.name
    }
    semantic_labels = {
        item.get("field", "").casefold(): item.get("label", "")
        for item in get_semantic_catalog().get("dimensions", [])
        if item.get("field") and item.get("label")
    }
    fields = []
    for table in schema:
        if not isinstance(table, dict) or table.get("name", "").casefold() not in referenced_tables:
            continue
        table_name = table["name"]
        for column in table.get("columns", []):
            if not isinstance(column, dict) or not column.get("name"):
                continue
            column_name = column["name"]
            field = f"{table_name}.{column_name}"
            label = semantic_labels.get(field.casefold(), "")
            if not _is_source_date_column(column, label):
                continue
            fields.append(SavedViewFilterField(
                field=field,
                label=label or field,
                kind="date",
                operators=["between"],
            ))

    _validate_source_filter_fields(fields, sql, dialect, schema)
    return fields


def _is_source_date_column(column, semantic_label=""):
    column_type = str(column.get("type", "")).casefold()
    if any(token in column_type for token in ("date", "time", "timestamp")):
        return True

    name = str(column.get("name", "")).casefold()
    normalized = re.sub(r"[^a-z0-9]+", "_", name).strip("_")
    has_time_suffix = normalized in {"date", "time", "datetime", "timestamp"} or normalized.endswith(
        ("_date", "_time", "_datetime", "_timestamp", "_at")
    )
    label_is_date = any(token in semantic_label for token in ("时间", "日期"))
    return has_time_suffix or label_is_date


def _validate_source_filter_fields(source_filters, sql, dialect, schema):
    if not source_filters:
        return
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.ParseError as exc:
        raise ValueError("查询 SQL 无法解析，不能配置源表筛选字段。") from exc
    tables = [item for item in schema if isinstance(item, dict)]
    referenced_tables = list(query.find_all(sqlglot.exp.Table))
    semantic_labels = {
        entry.get("field", "").casefold(): entry.get("label", "")
        for entry in get_semantic_catalog().get("dimensions", [])
        if entry.get("field") and entry.get("label")
    }
    seen_fields = set()
    for item in source_filters:
        if item.field in seen_fields:
            raise ValueError(f"源表筛选字段重复：{item.field}")
        seen_fields.add(item.field)
        parts = item.field.split(".")
        if len(parts) != 2:
            raise ValueError(f"源表筛选字段必须使用 table.column 格式：{item.field}")
        table_name, column_name = parts
        table = next((entry for entry in tables if entry.get("name", "").casefold() == table_name.casefold()), None)
        column = next((
            entry for entry in (table or {}).get("columns", [])
            if entry.get("name", "").casefold() == column_name.casefold()
        ), None)
        if not table or not column:
            raise ValueError(f"源表字段不存在于当前 Schema：{item.field}")
        semantic_label = semantic_labels.get(item.field.casefold(), "")
        if item.kind != "date" or not _is_source_date_column(column, semantic_label):
            raise ValueError(f"源表筛选字段必须是日期或时间字段：{item.field}")
        if set(item.operators) != {"between"}:
            raise ValueError(f"源表日期筛选只支持时间范围：{item.field}")
        matches = [
            entry for entry in referenced_tables
            if entry.name.casefold() == table_name.casefold()
        ]
        if len(matches) != 1:
            raise ValueError(f"源表字段未唯一出现在查询 SQL 中：{item.field}")


def _saved_view_source(view, request, engine, filter_dsl=None):
    dialect = engine.dialect.name
    alias = engine.dialect.identifier_preparer.quote_identifier("saved_view")
    base_sql = _saved_view_base_sql(
        view["sql"], BusinessQuerySpec.model_validate(view["query_spec"]),
        dialect, min(get_settings().query_max_rows, 1000),
    )
    conditions = []
    parameters = {}
    if request.search:
        search_fields = [
            f"CAST({alias}.{engine.dialect.identifier_preparer.quote_identifier(column)} AS VARCHAR) LIKE :_search"
            for column in view["columns"]
        ]
        if search_fields:
            conditions.append("(" + " OR ".join(search_fields) + ")")
            parameters["_search"] = f"%{request.search}%"
    filter_dsl = filter_dsl or _saved_view_filter_dsl(view, dialect, get_schema())
    filter_fields = {item.field: item for item in filter_dsl.filters}
    for index, item in enumerate(request.filters):
        definition = filter_fields.get(item.field)
        if not definition:
            raise ValueError(f"筛选字段未配置在 DSL 中：{item.field}")
        if item.operator not in definition.operators:
            raise ValueError(f"筛选操作符未配置在 DSL 中：{item.field} {item.operator}")
        field = f"{alias}.{engine.dialect.identifier_preparer.quote_identifier(item.field)}"
        parameter = f"_filter_{index}"
        kind = view.get("column_kinds", {}).get(item.field, "text")
        if item.operator == "contains":
            conditions.append(f"CAST({field} AS VARCHAR) LIKE :{parameter}")
            parameters[parameter] = f"%{item.value}%"
        elif item.operator == "equals":
            if kind == "number":
                parameters[parameter] = str(_parse_decimal_filter(item.value))
                conditions.append(f"CAST({field} AS DECIMAL) = CAST(:{parameter} AS DECIMAL)")
            else:
                conditions.append(f"CAST({field} AS VARCHAR) = :{parameter}")
                parameters[parameter] = item.value
        else:
            operator = ">=" if item.operator == "gte" else "<="
            if kind == "number":
                parameters[parameter] = str(_parse_decimal_filter(item.value))
                conditions.append(f"CAST({field} AS DECIMAL) {operator} CAST(:{parameter} AS DECIMAL)")
            elif kind == "date":
                try:
                    date.fromisoformat(item.value[:10])
                except ValueError as exc:
                    raise ValueError("日期筛选值应使用 YYYY-MM-DD 格式。") from exc
                conditions.append(f"CAST({field} AS VARCHAR) {operator} :{parameter}")
                parameters[parameter] = (
                    f"{item.value[:10]}T\uffff"
                    if item.operator == "lte" and len(item.value) == 10
                    else item.value
                )
            else:
                conditions.append(f"CAST({field} AS VARCHAR) {operator} :{parameter}")
                parameters[parameter] = item.value
    date_ranges = [*request.date_ranges]
    if request.date_range:
        date_ranges.append(request.date_range)
    source_filter_fields = {item.field: item for item in filter_dsl.source_filters}
    output_date_fields = {
        item.field for item in filter_dsl.filters
        if item.kind == "date" and "between" in item.operators
    }
    source_date_ranges = []
    output_date_ranges = []
    for date_range in date_ranges:
        if date_range.field in source_filter_fields:
            source_date_ranges.append(date_range)
        elif date_range.field in output_date_fields:
            output_date_ranges.append(date_range)
        else:
            raise ValueError(f"日期字段未配置在 DSL 中：{date_range.field}")
    base_sql, source_parameters = _apply_source_date_ranges(
        base_sql, source_date_ranges, source_filter_fields, dialect
    )
    parameters.update(source_parameters)
    source = f"FROM ({base_sql}) AS {alias}"
    for index, date_range in enumerate(output_date_ranges):
        definition = filter_fields.get(date_range.field)
        if not definition or definition.kind != "date" or "between" not in definition.operators:
            raise ValueError(f"日期字段未配置在 DSL 中：{date_range.field}")
        field = f"{alias}.{engine.dialect.identifier_preparer.quote_identifier(date_range.field)}"
        if date_range.start:
            parameter = f"_date_{index}_start"
            conditions.append(f"CAST({field} AS VARCHAR) >= :{parameter}")
            parameters[parameter] = date_range.start.isoformat()
        if date_range.end:
            parameter = f"_date_{index}_end"
            conditions.append(f"CAST({field} AS VARCHAR) <= :{parameter}")
            parameters[parameter] = f"{date_range.end.isoformat()}T\uffff"
    where_sql = " WHERE " + " AND ".join(conditions) if conditions else ""
    return source, where_sql, parameters


def _apply_source_date_ranges(sql, date_ranges, source_filter_fields, dialect):
    if not date_ranges:
        return sql, {}
    query = sqlglot.parse_one(sql, read=dialect)
    table_nodes = list(query.find_all(sqlglot.exp.Table))
    parameters = {}
    for index, date_range in enumerate(date_ranges):
        definition = source_filter_fields.get(date_range.field)
        if not definition or definition.kind != "date" or "between" not in definition.operators:
            raise ValueError(f"源表日期字段未配置在 DSL 中：{date_range.field}")
        table_name, column_name = date_range.field.split(".")
        matches = [item for item in table_nodes if item.name.casefold() == table_name.casefold()]
        if len(matches) != 1:
            raise ValueError(f"源表日期字段未唯一出现在查询 SQL 中：{date_range.field}")
        source_table = matches[0].alias_or_name
        column = sqlglot.exp.column(column_name, table=source_table)
        predicates = []
        if date_range.start:
            parameter = f"_source_date_{index}_start"
            parameters[parameter] = date_range.start.isoformat()
            predicates.append(sqlglot.exp.GTE(
                this=column.copy(), expression=sqlglot.exp.Placeholder(this=parameter)
            ))
        if date_range.end:
            parameter = f"_source_date_{index}_end"
            parameters[parameter] = f"{date_range.end.isoformat()}T\uffff"
            predicates.append(sqlglot.exp.LTE(
                this=column.copy(), expression=sqlglot.exp.Placeholder(this=parameter)
            ))
        condition = predicates[0]
        for predicate in predicates[1:]:
            condition = sqlglot.exp.and_(condition, predicate)
        query = query.where(condition, copy=False)
    return query.sql(dialect=dialect), parameters


def _parse_decimal_filter(value):
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("数值筛选请输入有效数字。") from exc
    if not parsed.is_finite():
        raise ValueError("数值筛选请输入有效数字。")
    return parsed


def _metric_evidence(query_spec: BusinessQuerySpec, catalog: dict) -> list[dict[str, str]]:
    candidates = [
        *catalog.get("semantic", {}).get("metrics", []),
        *catalog.get("registry", {}).get("metrics", []),
    ]
    definitions = []
    for requested in query_spec.metrics:
        metric = next((item for item in candidates if item.get("name") == requested), None)
        if metric:
            definitions.append({
                "name": requested,
                "definition": str(metric.get("definition", metric.get("description", ""))),
                "expression": str(metric.get("expression", "")),
            })
    return definitions


@app.get("/api/v1/history")
def history(limit: int = Query(default=20, ge=1, le=100)) -> dict:
    return {"items": get_history(limit)}
