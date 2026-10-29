import json
import logging
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

import sqlglot
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.domain.page_dsl import (
    default_saved_view_page_dsl,
    page_dsl_for_saved_view,
    validate_saved_view_page_dsl,
)
from app.domain.prompts import describe_prompts
from app.domain.query_registry import find_template, get_catalog
from app.domain.result_analysis import analyze_result, apply_chart_preference
from app.domain.schemas import (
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
from app.domain.semantic_layer import get_semantic_catalog
from app.domain.semantic_validation import (
    infer_time_range_field,
    validate_result_shape,
    validate_sql_semantics,
)
from app.domain.sql_guard import SQLValidationError, validate_select
from app.harness.observability import (
    get_trace_store,
    reset_current_trace,
    set_current_trace,
    trace_event,
)
from app.harness.tool_runtime import ToolContext
from app.harness.workflow import WorkflowRun, WorkflowState
from app.infrastructure.conversations import get_context, record_turn
from app.infrastructure.database import get_query_engine, get_schema, refresh_schema
from app.infrastructure.excel_export import create_workbook
from app.infrastructure.history import get_history, record_query
from app.infrastructure.query_executor import UnsupportedDialectError
from app.infrastructure.saved_views import SavedViewNotFound, create_view, get_view, list_views
from app.tools import get_tool_runtime
from app.workflows.insights import (
    conversation_requests_business_insights,
    generate_business_insights,
)
from app.workflows.text2sql import (
    PlannedQuery,
    QueryPlan,
    Text2SQLError,
    generate_plan,
    generate_saved_view_filter_fields,
    generate_saved_view_filter_values,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """应用启动时扫描一次 Schema；数据库不可用时保留健康检查。"""
    try:
        refresh_schema()
    except SQLAlchemyError:
        logger.exception("应用启动时读取数据库 Schema 失败；后续 Schema 请求会重试。")
    yield


app = FastAPI(title="Text2SQL API", version="0.4.0", lifespan=lifespan)
FRONTEND_PATH = Path(__file__).parent.parent / "static" / "index.html"


@app.middleware("http")
async def trace_http_request(request: Request, call_next):
    """Attach a bounded run trace to every HTTP request."""

    supplied_trace_id = request.headers.get("x-trace-id", "").strip()
    trace_id = supplied_trace_id if 0 < len(supplied_trace_id) <= 64 else uuid4().hex
    trace = get_trace_store().start(
        trace_id=trace_id,
        route=request.url.path,
        method=request.method,
    )
    token = set_current_trace(trace)
    started = time.perf_counter()
    try:
        response = await call_next(request)
        status = "ok" if response.status_code < 500 else "error"
        trace_event("http.response", kind="http", status=status, status_code=response.status_code)
        get_trace_store().finish(
            trace_id,
            status=status,
            duration_ms=round((time.perf_counter() - started) * 1000),
        )
        response.headers["X-Trace-Id"] = trace_id
        return response
    except Exception as exc:
        trace_event("http.failed", kind="http", status="error", error_type=type(exc).__name__)
        get_trace_store().finish(
            trace_id,
            status="error",
            duration_ms=round((time.perf_counter() - started) * 1000),
        )
        raise
    finally:
        reset_current_trace(token)


# 首页路由：把 app/static/index.html 单页前端返回给浏览器。
# include_in_schema=False：这条纯页面路由不出现在 /docs 自动生成的 API 文档里
@app.get("/", include_in_schema=False)
def frontend() -> FileResponse:
    # FileResponse 负责读取磁盘文件并作为响应体发回，前端所有交互都在这个页面完成
    return FileResponse(FRONTEND_PATH)


# 健康检查路由：部署环境（容器编排、负载均衡）用它探活。
# 只返回固定 JSON，不触碰数据库等重资源，保证探活本身开销最小
@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/v1/tools")
def list_tools() -> dict:
    """Expose model-safe tool definitions for debugging and governance."""

    return {"tools": get_tool_runtime().describe()}


@app.get("/api/v1/runtime")
def runtime_configuration() -> dict:
    """Return a secret-free runtime configuration snapshot."""

    settings = get_settings()
    return {
        "model": {
            "provider": settings.llm_provider,
            "model": settings.llm_model,
            "planner_model": settings.llm_planner_model or settings.llm_model,
            "insight_model": settings.llm_insight_model or settings.llm_model,
            "json_mode": settings.llm_json_mode,
            "structured_output": settings.llm_structured_output,
            "timeout_seconds": settings.llm_timeout_seconds,
            "max_retries": settings.llm_max_retries,
            "max_output_tokens": settings.llm_max_output_tokens,
            "max_concurrency": settings.llm_max_concurrency,
        },
        "context": {
            "max_input_tokens": settings.context_max_input_tokens,
            "reserved_output_tokens": settings.context_reserved_output_tokens,
            "schema_context_max_tables": settings.schema_context_max_tables,
        },
        "tools": get_tool_runtime().describe(),
        "trace": {
            "max_runs": settings.trace_max_runs,
            "persistent": bool(settings.trace_log_path.strip()),
        },
        "policy": {
            "tool_mode": settings.tool_policy_mode,
            "allowlist": [
                item.strip() for item in settings.tool_allowlist.split(",") if item.strip()
            ],
        },
        "prompts": describe_prompts(),
    }


@app.get("/api/v1/traces")
def list_recent_traces(limit: int = Query(default=20, ge=1, le=100)) -> dict:
    """List recent metadata-only traces from the in-memory window."""

    return {"traces": get_trace_store().list_recent(limit)}


@app.get("/api/v1/traces/{trace_id}")
def get_run_trace(trace_id: str) -> dict:
    """Return metadata-only events for a recent request trace."""

    trace = get_trace_store().get(trace_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="Trace 不存在或已超出内存保留窗口。")
    return trace.to_dict()


# Excel 导出路由：把前端当前已返回的数据生成 .xlsx 文件供下载。
# POST + 请求体：前端把一张或多张“工作表”（复合查询每个成功分析项一张）的
# 列名、行数据和表头以 JSON 提交，导出内容只包含当前页面已拿到的数据
@app.post("/api/v1/export/xlsx")
def export_xlsx(request: ExcelExportRequest) -> Response:
    # ExcelExportRequest 是 Pydantic 模型：FastAPI 自动把 JSON 请求体解析并校验成对象。
    # model_dump() 把每张工作表转成普通字典，再交给 excel_export 模块生成工作簿二进制
    workbook = create_workbook([sheet.model_dump() for sheet in request.sheets])
    return Response(
        content=workbook,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="text2sql-results.xlsx"'},
    )


# 数据库表结构路由：返回当前缓存的表和列信息（Schema）。
# 前端用它展示库表结构；Text2SQL 流程也用它保证提示词与真实库结构一致
@app.get("/api/v1/schema")
def schema() -> dict:
    try:
        return {"tables": get_schema()}
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503, detail="无法读取数据库 Schema，请检查数据库连接。"
        ) from exc


@app.post("/api/v1/schema/refresh")
def refresh_database_schema() -> dict:
    """手动重新扫描数据库结构并更新缓存。"""
    try:
        return {"tables": refresh_schema()}
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503, detail="无法刷新数据库 Schema，请检查数据库连接。"
        ) from exc


# 目录路由：返回固定查询模板和唯一指标目录。表、字段和外键由数据库 Schema 提供。
@app.get("/api/v1/catalog")
def catalog() -> dict:
    return {"registry": get_catalog(), "semantic": get_semantic_catalog()}


# 常用视图列表路由：返回所有已保存视图的摘要（不含筛选 DSL 明细）。
# response_model=list[SavedViewSummary]：FastAPI 按该模型校验并过滤返回字段，
# 前端左侧“常用数据”菜单据此渲染可点击的视图项
@app.get("/api/v1/saved-views", response_model=list[SavedViewSummary])
def saved_views() -> list[dict]:
    # 从本地存储读取全部视图，只挑出摘要需要的 5 个字段
    try:
        return [
            {
                **{key: item[key] for key in ("id", "name", "question", "columns", "created_at")},
                "insights_requested": item.get("insights_requested", False),
                "page_dsl": page_dsl_for_saved_view(item),
            }
            for item in list_views()
        ]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"常用视图页面配置无效：{exc}") from exc


# 保存常用视图路由：把一条已通过校验的查询固化为免登录分享的“常用数据”标签。
# 声明为 async：内部需要 await 调用大模型解析自然语言筛选描述
@app.post("/api/v1/saved-views", response_model=SavedViewSummary)
async def create_saved_view(request: SavedViewCreate) -> dict:
    """把一条通过安全/语义校验的查询保存为常用视图，并固化筛选配置（DSL）。"""
    engine = get_query_engine()
    settings = get_settings()
    try:
        # 第一步：对提交的 SQL 做安全校验、语义校验并真实只读执行一遍，
        # 拿到输出列和各列类型；任何一步失败都不能保存
        safe_sql, columns, kinds = _validated_saved_view_query(request, engine, settings)
        # 自然语言筛选描述只用于展示；运行时真正生效的是结构化的 filter_dsl
        filter_description = (request.filter_description or "").strip()
        if request.filter_dsl:
            # 分支一：前端已展示过 DSL 预览且用户确认过，这里回验该 DSL 是否合法
            filter_dsl = _validate_confirmed_filter_dsl(
                request.filter_dsl, columns, kinds, safe_sql, engine.dialect.name, get_schema()
            )
        elif filter_description:
            # 分支二：只有自然语言描述 → 调模型解析成 DSL（前端须先预览确认后再保存）
            filter_dsl = await _compile_filter_dsl(
                filter_description, request.question, columns, kinds
            )
        else:
            # 分支三：没有配置筛选 → 按输出列生成默认 DSL（前 12 列都可筛）
            filter_dsl = _default_filter_dsl(columns, kinds)
        schema_signature = _saved_view_schema_signature(
            safe_sql, engine.dialect.name, get_schema()
        )
        page_dsl = default_saved_view_page_dsl(filter_dsl)
        if request.page_dsl:
            # 页面可以调整组件布局；筛选配置仍以服务端确认过的 DSL 为准。
            page_dsl = validate_saved_view_page_dsl(request.page_dsl, filter_dsl)
        # 筛选配置确定后才落盘：视图固化为带版本的 DSL，供运行时按筛选重放查询
        view = create_view(
            name=request.name,
            question=request.question,
            sql=safe_sql,
            query_spec=request.query_spec.model_dump(mode="json"),
            columns=columns,
            column_kinds=kinds,
            filter_description=filter_description,
            page_dsl=page_dsl.model_dump(mode="json", by_alias=True),
            insights_requested=request.insights_requested,
            schema_signature=schema_signature,
        )
    # 下面按异常类型区分 HTTP 状态码语义：请求内容的问题用 4xx，依赖故障用 5xx
    # 422（无法处理的实体）：SQL 没通过安全校验，属于请求本身不合法
    except SQLValidationError as exc:
        raise HTTPException(status_code=422, detail=f"查询安全校验失败，不能保存：{exc}") from exc
    # 400（错误请求）：SQL 合法但在数据库上执行失败
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=400, detail="查询执行失败，无法保存该视图。") from exc
    # 422：筛选字段/DSL 等参数校验不过
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # 503（服务不可用）：依赖的大模型服务没配置或调用失败
    except Text2SQLError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    # 只返回摘要字段（与 SavedViewSummary 对应），DSL 明细留在存储里按需读取
    return {
        **{key: view[key] for key in ("id", "name", "question", "columns", "created_at")},
        "insights_requested": view.get("insights_requested", False),
        "page_dsl": page_dsl_for_saved_view(view),
    }


# 筛选预览路由：把自然语言筛选描述解析成结构化 DSL 给用户看，但【不保存】。
# 这是“预览 + 确认”机制的前半步：用户确认 DSL 内容后，保存路由才会把它持久化
@app.post("/api/v1/saved-views/filter-preview")
async def preview_saved_view_filters(request: SavedViewFilterPreviewRequest) -> dict:
    """把自然语言筛选描述解析成 DSL 预览，供用户确认后再决定是否保存。"""
    engine = get_query_engine()
    settings = get_settings()
    try:
        # 复用保存路由的校验逻辑（但不落盘），拿到查询的输出列和各列类型
        _, columns, kinds = _validated_saved_view_query(request, engine, settings)
        # 调用模型解析描述；模型只能引用真实输出列，见 _compile_filter_dsl 的二次校验
        filter_dsl = await _compile_filter_dsl(
            request.filter_description.strip(), request.question, columns, kinds
        )
    # 异常处理与保存路由一致：校验/参数问题 422、库执行失败 400、模型不可用 503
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
async def run_saved_view(view_id: str, request: SavedViewRunRequest) -> SavedViewRunResponse:
    """重新安全校验保存的查询，再按允许的条件筛选并返回一页数据。"""
    # 路径参数 view_id 定位具体视图：404 表示资源不存在；503 表示本地存储文件异常
    try:
        view = get_view(view_id)
    except SavedViewNotFound as exc:
        raise HTTPException(status_code=404, detail="常用视图不存在。") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    started = time.perf_counter()
    # 每次运行读取当前数据库配置和 Schema，用于检查 SQL 安全性及筛选字段兼容性
    engine = get_query_engine()
    settings = get_settings()
    tables = get_schema()
    # 还原保存时的查询意图，用来区分 SQL 中用户指定的 LIMIT 与系统追加的行数上限
    query_spec = BusinessQuerySpec.model_validate(view["query_spec"])
    # 视图查询行数上限：不超过全局上限且最多 1000 行，作为基础 SQL 的行数限制
    row_limit = min(settings.query_max_rows, 1000)
    try:
        # 查询意图已在保存时校验；普通运行只重验 SQL 安全，不重复识别业务意图
        # 1) 安全校验基础 SQL：只允许单条只读 SELECT，并对齐行数上限
        safe_sql = _saved_view_base_sql(view["sql"], query_spec, engine.dialect.name, row_limit)
        # 先检查保存时记录的源表结构，再校验 DSL，确保结构变化时返回明确的重存提示。
        saved_signature = view.get("schema_signature")
        if saved_signature is not None and _saved_view_schema_signature(
            safe_sql, engine.dialect.name, tables
        ) != saved_signature:
            raise HTTPException(
                status_code=422,
                detail="常用视图引用的表结构或字段类型已变化，请重新保存该视图。",
            )
        # 2) 每个已保存输出列都必须有类型信息，否则筛选/排序无法按类型处理
        if not set(view["columns"]).issubset(set(view.get("column_kinds", {}))):
            raise HTTPException(status_code=422, detail="常用视图字段信息无效，请重新保存该视图。")
        # 结构兼容后再还原 DSL，避免旧 DSL 的字段/类型错误遮住表结构变化提示。
        filter_dsl = _saved_view_filter_dsl(view, engine.dialect.name, tables)
        # 新版页面 DSL 带有布局和动作；老视图会在这里由筛选 DSL 临时补出默认页面。
        page_dsl = page_dsl_for_saved_view(view, filter_dsl)
        # 3) 构造查询：基础 SQL 包成子查询，筛选条件加在外层（值全部走绑定参数）
        source, where_sql, parameters = _saved_view_source(
            view, request, engine, filter_dsl, base_sql=safe_sql
        )
        # 4) 先查满足条件的总行数，前端分页器需要 total；COUNT 同样要过安全校验
        count_sql = validate_select(
            f"SELECT COUNT(*) AS total {source}{where_sql}", engine.dialect.name, 1
        )
        _, count_rows, _ = _execute_readonly_via_tool(
            engine, count_sql, 1, settings.query_timeout_seconds, parameters
        )
        total = int(count_rows[0]["total"]) if count_rows else 0
        # 子查询别名做方言级转义，避免与数据库关键字冲突
        quoted_alias = engine.dialect.identifier_preparer.quote_identifier("saved_view")
        sort_sql = ""
        if request.sort_by:
            # 排序字段必须在 DSL 允许的列表内，防止拼接出意外的排序表达式
            if request.sort_by not in filter_dsl.sort_fields:
                raise HTTPException(status_code=422, detail="排序字段不在查询结果中。")
            sort_field = engine.dialect.identifier_preparer.quote_identifier(request.sort_by)
            sort_sql = f" ORDER BY {quoted_alias}.{sort_field} {request.sort_direction.upper()}"
        # 5) 分页取数：LIMIT 多取 1 行（page_size + 1），由 execute_readonly 用来判断是否截断
        offset = (request.page - 1) * request.page_size
        page_sql = (
            f"SELECT {quoted_alias}.* {source}{where_sql}{sort_sql} "
            f"LIMIT {request.page_size + 1} OFFSET {offset}"
        )
        safe_page_sql = validate_select(page_sql, engine.dialect.name, request.page_size + 1)
        columns, rows, truncated = _execute_readonly_via_tool(
            engine, safe_page_sql, request.page_size, settings.query_timeout_seconds, parameters
        )
        # 保存后如果 SQL 的输出字段变了，旧 DSL/类型信息可能不再适用，提示重新保存
        if columns != view["columns"]:
            raise HTTPException(status_code=422, detail="查询结果字段结构已变化，请重新保存该视图。")
    # 数据库侧故障返回 400；视图配置/请求参数不合法返回 422
    except (SQLAlchemyError, UnsupportedDialectError) as exc:
        raise HTTPException(status_code=400, detail="常用视图查询失败，请检查数据库状态。") from exc
    except (SQLValidationError, ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=f"常用视图配置无效：{exc}") from exc

    # 只有保存时记录了建议意图，默认才重新生成；调用方也可显式开启或关闭。
    include_insights = (
        view.get("insights_requested", False)
        if request.include_insights is None
        else request.include_insights
    )
    # 翻页和导出会显式关闭，避免重复调用模型。
    insights = None
    if include_insights:
        try:
            # 建议看完整筛选结果的有界样本，而不是只看当前页，避免分页改变分析结论。
            insight_sql = validate_select(
                f"SELECT {quoted_alias}.* {source}{where_sql}{sort_sql} LIMIT {row_limit}",
                engine.dialect.name,
                row_limit,
            )
            insight_columns, insight_rows, insight_truncated = _execute_readonly_via_tool(
                engine, insight_sql, row_limit, settings.query_timeout_seconds, parameters
            )
            # 把实际筛选值也交给分析器，帮助它理解当前结果对应的查询范围。
            insight_filters = {
                "search": request.search,
                "filters": [item.model_dump(mode="json") for item in request.filters],
                "date_ranges": [
                    item.model_dump(mode="json")
                    for item in (*request.date_ranges, *([request.date_range] if request.date_range else []))
                ],
            }
            insights = await generate_business_insights(
                question=(
                    f"{view['question']}\n本次筛选条件："
                    f"{json.dumps(insight_filters, ensure_ascii=False, default=str)}"
                ),
                sql=insight_sql,
                summary=f"筛选后共 {total} 行，建议分析样本读取了 {len(insight_rows)} 行。",
                columns=insight_columns,
                rows=insight_rows,
                schema=tables,
                truncated=insight_truncated or total > len(insight_rows),
            )
        except Text2SQLError as exc:
            # 建议生成失败时保留已经查到的数据，只提示分析暂不可用。
            insights = BusinessInsights(status="unavailable", summary=str(exc))
        except (SQLAlchemyError, UnsupportedDialectError, SQLValidationError):
            logger.exception("读取常用视图建议样本失败")
            insights = BusinessInsights(
                status="unavailable",
                summary="数据查询已完成，但经营建议暂不可用。",
            )
    # 响应除分页数据外，还带回当前生效的 DSL 和日期列，前端据此渲染筛选表单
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
        page_dsl=page_dsl,
        insights=insights,
        rows=rows,
        total=total,
        page=request.page,
        page_size=request.page_size,
        truncated=truncated,
        duration_ms=round((time.perf_counter() - started) * 1000),
    )


# 视图内自然语言筛选：选中常用视图后，输入框里的话（如“只看上月记录”）
# 不再触发普通 Text2SQL，而是解析成【当前视图 DSL 允许的】筛选条件
@app.post("/api/v1/saved-views/{view_id}/ask")
async def ask_saved_view(view_id: str, request: SavedViewAskRequest) -> dict:
    """把用户的话转换成视图支持的筛选条件，再走同一条查询路径。"""
    # 先确认视图存在：404 表示视图不存在，503 表示本地存储异常
    try:
        view = get_view(view_id)
    except SavedViewNotFound as exc:
        raise HTTPException(status_code=404, detail="常用视图不存在。") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    try:
        # 读取视图的筛选 DSL，确定模型可用的字段范围（结果列 + 源表日期列）
        engine = get_query_engine()
        filter_dsl = _saved_view_filter_dsl(view, engine.dialect.name, get_schema())
        # 把每个可筛字段连同 scope（result=输出列 / source=源表日期列）交给模型解析
        parsed = await generate_saved_view_filter_values(
            request.question,
            [
                {**item.model_dump(mode="json"), "scope": scope}
                for scope, items in (("result", filter_dsl.filters), ("source", filter_dsl.source_filters))
                for item in items
            ],
        )
        # 把模型输出逐条校验并转成类型安全对象：非法字段/操作符/值在这里被拒绝
        filters, date_ranges, search = _compile_saved_view_filter_values(parsed, filter_dsl)
        # 组装成与手动筛选等价的标准运行请求（固定从第 1 页开始展示）
        run_request = SavedViewRunRequest(
            search=search,
            filters=filters,
            date_ranges=date_ranges,
            sort_by=request.sort_by,
            sort_direction=request.sort_direction,
            page=1,
            page_size=request.page_size,
        )
    # 模型服务不可用给 503；解析出的筛选内容不合法给 422
    except Text2SQLError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # 复用 run_saved_view 执行查询：保证自然语言入口与手动筛选入口逻辑完全一致
    result = await run_saved_view(view_id, run_request)
    # 额外返回“实际生效的筛选条件”，前端可以展示用户的话被翻译成了什么
    return {
        **result.model_dump(mode="json", by_alias=True),
        "applied_question": request.question,
        "applied_filters": [item.model_dump(mode="json") for item in filters],
        "applied_date_ranges": [item.model_dump(mode="json") for item in date_ranges],
        "search": search,
    }

    # 主查询接口：用户输入问题后，触发该接口执行查询
@app.post("/api/v1/query", response_model=QueryResponse)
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
        # 复合问题中的每项分析各自检查，最多修复一次；某项失败时继续处理其余项。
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
    """按顺序检查 SQL、核对查询要求、至多修复一次、只读执行并检查结果列。

    每项分析各有一次修复机会；预设查询出错时不会自动修复。
    """
    started = time.perf_counter()
    settings = get_settings()
    # 业务意图要求时间范围但没指明字段时，从 SQL 引用的真实源表推断日期字段，
    # 避免虚构数据库里不存在的列
    if query_spec.time_range and not query_spec.time_range.field:
        query_spec.time_range.field = infer_time_range_field(sql, engine.dialect.name, tables)
    repair_attempted = False  # 标记本项是否已用掉唯一一次修复机会

    # 内部函数：对候选 SQL 跑语义校验，返回逐项检查结果（通过/未通过 + 原因）
    def check_semantics(candidate):
        return validate_sql_semantics(candidate, query_spec, engine.dialect.name, tables, model_catalog)

    # 内部函数：一次有界修复——把失败 SQL 和原因交回模型重新生成；
    # 修复结果同样要过安全校验和语义校验，任一不过都直接判失败
    async def repair(candidate, failure):
        nonlocal repair_attempted
        repair_attempted = True
        repaired = await generate_plan(
            question, tables, engine.dialect.name, catalog=model_catalog,
            conversation=previous_turns,
            repair_context={"sql": candidate, "error": failure, "query_spec": query_spec.model_dump_json()},
        )
        repaired_sql = repaired.sql
        # 模型若改成反问或返回空 SQL，视为修复失败
        if repaired.action != "execute" or not repaired_sql:
            raise Text2SQLError(repaired.clarification_question or "SQL 修复未返回查询。")
        # 修复后的 SQL 同样需要推断时间字段
        if query_spec.time_range and not query_spec.time_range.field:
            query_spec.time_range.field = infer_time_range_field(repaired_sql, engine.dialect.name, tables)
        # 修复结果必须重新过安全校验，防止修复过程引入危险语句
        safe = validate_select(repaired_sql, engine.dialect.name, row_limit)
        checks = check_semantics(safe)
        errors = [check.detail for check in checks if not check.passed]
        if errors:
            raise Text2SQLError("修复后的 SQL 仍未通过语义校验：" + "；".join(errors))
        return safe, checks

    # 检查是否安全
    # 第一轮主流程：AST 安全校验（只读 SELECT、行数上限）→ 语义校验
    safe_sql = validate_select(sql, engine.dialect.name, row_limit)
    semantic_checks = check_semantics(safe_sql)
    semantic_errors = [check.detail for check in semantic_checks if not check.passed]
    if semantic_errors:
        # 预设模板是人工审核过的 SQL，失败即失败，不自动修复
        if mode == "template":
            raise Text2SQLError("查询模板未通过语义校验：" + "；".join(semantic_errors))
        # AI 生成的 SQL 还有修复机会：带着失败原因重新生成
        safe_sql, semantic_checks = await repair(safe_sql, "语义校验失败：" + "；".join(semantic_errors))
    try:
        # 在只读连接上执行，带执行超时和行数限制
        columns, rows, truncated = _execute_readonly_via_tool(
            engine, safe_sql, row_limit, settings.query_timeout_seconds
        )
    except SQLAlchemyError as exc:
        # 执行失败时再用掉修复机会重试一次；模板查询和已修复过的不重试
        if mode == "template" or repair_attempted:
            raise
        safe_sql, semantic_checks = await repair(
            safe_sql, "数据库执行失败：" + str(getattr(exc, "orig", exc))[:500]
        )
        columns, rows, truncated = _execute_readonly_via_tool(
            engine, safe_sql, row_limit, settings.query_timeout_seconds
        )
    # 第三道校验：实际返回的列要覆盖业务意图要求的指标/维度字段
    result_checks = validate_result_shape(query_spec, columns, safe_sql, engine.dialect.name)
    result_errors = [check.detail for check in result_checks if not check.passed]
    if result_errors and mode != "template" and not repair_attempted:
        # 还有修复机会时按“结果结构不符”修复并重跑，修完再校验一遍
        safe_sql, semantic_checks = await repair(safe_sql, "结果结构校验失败：" + "；".join(result_errors))
        columns, rows, truncated = _execute_readonly_via_tool(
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


def _execute_readonly_via_tool(engine, sql, max_rows, timeout_seconds, parameters=None):
    """Execute SQL only through the allowlisted, re-validating tool boundary."""

    result = get_tool_runtime().invoke(
        "execute_readonly_sql",
        {
            "sql": sql,
            "max_rows": max_rows,
            "timeout_seconds": timeout_seconds,
            "parameters": parameters or {},
        },
        context=ToolContext(engine=engine),
    )
    return result.columns, result.rows, result.truncated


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


def _saved_view_base_sql(sql, query_spec, dialect, max_rows):
    """校验保存的 SQL，并在必要时剥掉与系统上限相同的 LIMIT，保证筛选/计数不被截断。"""
    # 安全校验：只允许单条只读 SELECT，并强制对齐行数上限
    safe_sql = validate_select(sql, dialect, max_rows)
    # 业务意图未限定行数、而 SQL 末尾 LIMIT 恰好等于系统上限时，视为系统注入的
    # 截断而非用户意图，需要去掉，否则后续筛选和计数会被这个 LIMIT 截断
    if query_spec.limit is None:
        # sqlglot.parse_one 把 SQL 文本解析成 AST（抽象语法树），read 指定数据库方言
        query = sqlglot.parse_one(safe_sql, read=dialect)
        limit = query.args.get("limit")
        if limit is not None:
            expression = limit.expression
            # 只处理“LIMIT 数字字面量”且值恰好等于上限的情况
            if (
                isinstance(expression, sqlglot.exp.Literal)
                and expression.is_number
                and int(expression.this) == max_rows
            ):
                # 直接在 AST 上移除 LIMIT 节点，再按方言序列化回 SQL 文本
                query.set("limit", None)
                safe_sql = query.sql(dialect=dialect)
    return safe_sql


def _saved_view_schema_signature(sql, dialect, schema):
    """记录 SQL 引用表的列名和数据库类型，供常用视图运行时发现结构变化。"""
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.ParseError as exc:
        raise ValueError("查询 SQL 无法解析，不能检查源表结构。") from exc

    referenced_tables = {
        table.name.casefold()
        for table in query.find_all(sqlglot.exp.Table)
        if table.name
    }
    signature = []
    for table in schema:
        if not isinstance(table, dict):
            continue
        table_name = str(table.get("name", ""))
        if not table_name or table_name.casefold() not in referenced_tables:
            continue
        columns = [
            {
                "name": str(column.get("name", "")),
                "type": " ".join(str(column.get("type", "")).upper().split()),
            }
            for column in table.get("columns", [])
            if isinstance(column, dict) and column.get("name")
        ]
        signature.append({
            "table": table_name,
            "columns": sorted(columns, key=lambda column: column["name"].casefold()),
        })
    return sorted(signature, key=lambda table: table["table"].casefold())


def _column_kinds(columns, rows):
    """根据实际数据推断每列类型（number/date/text），决定该列可用哪些筛选操作符。"""
    kinds = {}
    for column in columns:
        # 只看非空值，空值不参与类型判断
        values = [row.get(column) for row in rows if row.get(column) is not None]
        if not values:
            # 整列为空时按列名猜测：像 created_at/更新时间 这类命名归为 date，否则 text
            kinds[column] = "date" if re.search(
                r"(?:created|updated|create|update)[_ ]?(?:at|time|date)|创建时间|更新时间",
                column,
                re.IGNORECASE,
            ) else "text"
        # 所有值都是数字（布尔除外）→ number
        elif all(isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) for value in values):
            kinds[column] = "number"
        # 所有值都是日期对象，或都是 YYYY-MM-DD 形式的字符串 → date
        elif all(isinstance(value, (date, datetime)) for value in values) or all(
            isinstance(value, str)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T].*)?", value)
            for value in values
        ):
            kinds[column] = "date"
        # 所有值都是数字字符串（数据库返回文本型数字时）→ number
        elif all(isinstance(value, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", value) for value in values):
            kinds[column] = "number"
        else:
            kinds[column] = "text"
    return kinds


def _validated_saved_view_query(request, engine, settings):
    """保存/预览前的完整校验：安全校验 → 语义校验 → 试执行 → 结果结构校验。

    返回通过校验的 SQL、输出列名和各列类型；任一步失败都会抛出 HTTPException。
    """
    # 安全校验（SQLGlot AST 级）：只放行单条只读 SELECT 并对齐行数上限
    safe_sql = _saved_view_base_sql(
        request.sql, request.query_spec, engine.dialect.name, settings.query_max_rows
    )
    # 语义校验：查询结果要能支撑声明的业务意图（指标/维度等）
    checks = validate_sql_semantics(
        safe_sql,
        request.query_spec,
        engine.dialect.name,
        get_schema(),
        {**get_catalog(), **get_semantic_catalog()},
    )
    errors = [check.detail for check in checks if not check.passed]
    if errors:
        raise HTTPException(
            status_code=422,
            detail="查询未通过语义校验，不能保存：" + "；".join(errors),
        )
    # 真实执行一遍：确认 SQL 在当前库能跑通，同时取回实际输出列用于后续校验
    columns, rows, _ = _execute_readonly_via_tool(
        engine,
        safe_sql,
        settings.query_max_rows,
        settings.query_timeout_seconds,
    )
    # 结果结构校验：实际返回的列要覆盖业务意图要求的字段
    result_checks = validate_result_shape(
        request.query_spec, columns, safe_sql, engine.dialect.name
    )
    result_errors = [check.detail for check in result_checks if not check.passed]
    if result_errors:
        raise HTTPException(
            status_code=422,
            detail="查询结果不符合业务意图，不能保存：" + "；".join(result_errors),
        )
    # 重名列会让筛选/排序产生歧义，直接拒绝保存
    if len(columns) != len(set(columns)):
        raise HTTPException(status_code=422, detail="查询结果存在重名字段，请先调整查询列别名。")
    # 全部校验通过后，按实际数据推断各列类型
    return safe_sql, columns, _column_kinds(columns, rows)


async def _compile_filter_dsl(description, question, columns, kinds):
    """调用模型把自然语言筛选描述解析成 DSL；可筛字段只能来自查询输出列。"""
    # 只把真实输出列和列类型传给模型，从源头限制模型可引用的字段
    parsed = await generate_saved_view_filter_fields(description, question, columns, kinds)
    unmatched = parsed.get("unmatched", [])
    raw_filters = parsed.get("filters", [])
    # 模型输出不可全信：先做基本结构检查，防住格式异常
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
        # 二次防线：即使模型漏报 unmatched，也要确保字段确实存在于输出列
        if field not in columns:
            raise HTTPException(
                status_code=422,
                detail=f"筛选字段不在查询结果中：{field}。可筛字段只能来自查询输出列。",
            )
        # 同一字段重复出现时只保留第一次
        if field in seen_fields:
            continue
        seen_fields.add(field)
        # 字段类型决定可用操作符（日期只支持范围，数字可比较，文本可包含/相等）
        kind = kinds.get(field, "text")
        operators = _filter_operators(kind)
        label = item.get("label")
        # 中文标签最长 40 字符，缺省时直接用字段名
        filter_fields.append({
            "field": field,
            "label": label.strip()[:40] if isinstance(label, str) and label.strip() else field,
            "kind": kind,
            "operators": operators,
        })
    if not filter_fields:
        raise HTTPException(status_code=422, detail="没有从描述中识别出可筛选字段，请换一种说法。")
    # 限制筛选字段数量，避免单个标签配置过重
    if len(filter_fields) > 12:
        raise HTTPException(status_code=422, detail="一个标签最多配置 12 个筛选字段。")
    # 排序字段默认放开为全部输出列（真正排序时还会再校验）
    return SavedViewFilterDSL(filters=filter_fields, sort_fields=columns)


def _compile_saved_view_filter_values(parsed, filter_dsl):
    """校验模型解析出的筛选值并转成类型安全对象；只放行 DSL 允许的字段和操作符。

    返回 (输出列筛选, 日期范围筛选, 全文检索词) 三元组；识别不到有效条件时抛错。
    """
    raw_filters = parsed.get("filters", [])
    raw_date_ranges = parsed.get("date_ranges", [])
    raw_search = parsed.get("search")
    clarification = parsed.get("clarification")
    # 先做结构检查：模型输出不符合预期格式时直接报错
    if not isinstance(raw_filters, list) or not isinstance(raw_date_ranges, list):
        raise TypeError("自然语言筛选解析结果格式无效，请调整说法后重试。")

    # 建“字段名 → DSL 定义”的索引，逐条核对模型给出的筛选是否被允许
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
        # 字段不在 DSL 里 → 拒绝，防止模型越权筛选未配置的列
        if not definition:
            raise ValueError(f"字段不属于当前表格可筛范围：{field}")
        # 日期字段只允许 between（走独立的日期范围处理）；操作符必须在允许列表内
        if definition.kind == "date" or operator not in definition.operators:
            raise ValueError(f"当前表格不支持该筛选条件：{definition.label}")
        # 筛选值必须是字符串/数字且不是布尔值
        value = item.get("value")
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise TypeError(f"筛选值无效：{definition.label}")
        value = str(value).strip()
        if not value or len(value) > 500:
            raise ValueError(f"筛选值无效：{definition.label}")
        # 数字字段统一转成标准数字字符串，避免 "1.0" 与 "1" 被当成不同值
        if definition.kind == "number":
            value = str(_parse_decimal_filter(value))
        filters.append(SavedViewFilter(field=field, operator=operator, value=value))

    date_ranges = []
    for item in raw_date_ranges:
        if not isinstance(item, dict):
            raise TypeError("自然语言日期筛选解析结果格式无效。")
        field = item.get("field")
        definition = definitions.get(field)
        # 日期范围只允许配置为支持 between 的日期字段
        if not definition or definition.kind != "date" or "between" not in definition.operators:
            raise ValueError(f"日期字段不属于当前表格可筛范围：{field}")
        date_ranges.append(SavedViewDateRange(
            field=field,
            start=item.get("start"),
            end=item.get("end"),
        ))

    # 全文检索词：可选，最长 200 字符
    if raw_search is not None and not isinstance(raw_search, str):
        raise ValueError("全文检索词格式无效。")
    search = raw_search.strip() if isinstance(raw_search, str) else None
    if search and len(search) > 200:
        raise ValueError("全文检索词不能超过 200 个字符。")
    # 一个有效条件都没有：优先展示模型的澄清追问，否则给通用提示
    if not filters and not date_ranges and not search:
        message = clarification.strip() if isinstance(clarification, str) else ""
        raise ValueError(message or "没有识别到当前表格支持的筛选条件，请明确字段和值。")
    # 条件数量上限与 _compile_filter_dsl 保持一致
    if len(filters) > 12 or len(date_ranges) > 12:
        raise ValueError("一次自然语言筛选最多支持 12 个筛选条件。")
    return filters, date_ranges, search or None


def _filter_operators(kind):
    """返回某字段类型允许的筛选操作符：日期区间、数字比较、文本包含/相等。"""
    return {
        "date": ["between"],
        "number": ["equals", "gte", "lte"],
        "text": ["contains", "equals"],
    }[kind]


def _default_filter_dsl(columns, kinds):
    """没有自然语言筛选描述时生成默认 DSL：前 12 个输出列全部可筛、可排序。"""
    return SavedViewFilterDSL(
        filters=[
            # 标签暂用字段名本身，操作符按推断出的字段类型给出
            {"field": field, "label": field, "kind": kinds.get(field, "text"), "operators": _filter_operators(kinds.get(field, "text"))}
            for field in columns[:12]
        ],
        sort_fields=columns,
    )


def _validate_confirmed_filter_dsl(filter_dsl, columns, kinds, sql, dialect, schema):
    """回验前端确认后的筛选 DSL：字段、类型、操作符必须与服务端推断完全一致。"""
    # 先用 Pydantic 模型校验整体结构（字段名、类型枚举等）
    filter_dsl = SavedViewFilterDSL.model_validate(filter_dsl)
    if not filter_dsl.filters:
        raise HTTPException(status_code=422, detail="筛选 DSL 至少需要配置一个筛选字段。")
    seen_fields = set()
    for item in filter_dsl.filters:
        # 每个筛选字段必须是真实输出列且不重复
        if item.field not in columns:
            raise HTTPException(status_code=422, detail=f"筛选字段不在查询结果中：{item.field}。")
        if item.field in seen_fields:
            raise HTTPException(status_code=422, detail=f"筛选 DSL 字段重复：{item.field}。")
        seen_fields.add(item.field)
        # 类型与操作符必须与按真实数据推断的结果一致，防止前端篡改
        kind = kinds.get(item.field, "text")
        if item.kind != kind or set(item.operators) != set(_filter_operators(kind)):
            raise HTTPException(status_code=422, detail=f"筛选 DSL 字段类型或操作符无效：{item.field}。")
    if not set(filter_dsl.sort_fields).issubset(columns):
        raise HTTPException(status_code=422, detail="DSL 排序字段不在查询结果中。")
    # 源表日期字段不写死在标签里：运行时由真实 Schema 和查询源表自动发现，
    # 见 _discover_source_date_filters，避免 Schema 变化后标签失效
    if filter_dsl.source_filters:
        raise HTTPException(status_code=422, detail="源表日期筛选字段由数据库 Schema 和查询源表自动发现，无需写入标签 DSL。")
    return filter_dsl


def _saved_view_filter_dsl(view, dialect, schema):
    """读取视图的筛选 DSL 并校验；旧数据没有 DSL 时按输出列生成兼容版本。

    最后自动发现源表日期字段（source_filters），供“聚合前的日期筛选”使用。
    """
    page_dsl = view.get("page_dsl")
    raw_dsl = (
        page_dsl.get("filterDsl") or page_dsl.get("filter_dsl")
        if isinstance(page_dsl, dict)
        else None
    ) or view.get("filter_dsl")
    if not raw_dsl:
        # 兼容旧数据：按输出列逐个生成可筛字段（最多 12 个），等价于默认 DSL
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
    # 用 Pydantic 模型还原 DSL 的结构化表示
    filter_dsl = SavedViewFilterDSL.model_validate(raw_dsl)
    kinds = view.get("column_kinds", {})
    # DSL 内容必须与服务端推断一致：字段在输出列内、类型匹配、操作符合法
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
    # 从真实 Schema + 查询 SQL 引用的源表自动发现日期字段（不写死在标签里）
    source_filters = _discover_source_date_filters(
        view["sql"], dialect, schema
    )
    # 输出列里已有的日期字段不再作为源表字段，避免同一日期被双重筛选
    output_fields = {item.field.casefold() for item in filter_dsl.filters}
    source_filters = [
        item for item in source_filters
        if item.field.rsplit(".", 1)[-1].casefold() not in output_fields
    ]
    return filter_dsl.model_copy(update={"source_filters": source_filters})


def _discover_source_date_filters(sql, dialect, schema):
    """Build source date filters from tables used by the saved query and live schema."""
    # 把 SQL 解析成 AST，提取查询实际引用的表名（与查询无关的表不进入筛选范围）
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.ParseError as exc:
        raise ValueError("查询 SQL 无法解析，不能发现源表日期字段。") from exc

    referenced_tables = {
        table.name.casefold()
        for table in query.find_all(sqlglot.exp.Table)
        if table.name
    }
    fields = []
    for table in schema:
        # 只遍历查询真正用到的表
        if not isinstance(table, dict) or table.get("name", "").casefold() not in referenced_tables:
            continue
        table_name = table["name"]
        for column in table.get("columns", []):
            if not isinstance(column, dict) or not column.get("name"):
                continue
            column_name = column["name"]
            # 字段名写成 table.column，跨表重名列也能唯一定位
            field = f"{table_name}.{column_name}"
            # 按真实列类型和列名判断日期字段，不维护第二份字段清单。
            if not _is_source_date_column(column):
                continue
            fields.append(SavedViewFilterField(
                field=field,
                label=field,
                kind="date",
                operators=["between"],
            ))

    # 收尾再整体校验一遍：字段存在、类型正确且在 SQL 中唯一出现
    _validate_source_filter_fields(fields, sql, dialect, schema)
    return fields


def _is_source_date_column(column):
    """判断真实 Schema 中的列是否为日期/时间字段：只看列类型和列名。"""
    # 数据库类型名含 date/time/timestamp 直接认定
    column_type = str(column.get("type", "")).casefold()
    if any(token in column_type for token in ("date", "time", "timestamp")):
        return True

    # 类型看不出时按列名猜：created_at、order_date 这类命名视为时间字段
    name = str(column.get("name", "")).casefold()
    normalized = re.sub(r"[^a-z0-9]+", "_", name).strip("_")
    has_time_suffix = normalized in {"date", "time", "datetime", "timestamp"} or normalized.endswith(
        ("_date", "_time", "_datetime", "_timestamp", "_at")
    )
    return has_time_suffix


def _validate_source_filter_fields(source_filters, sql, dialect, schema):
    """逐条校验自动发现的源表日期字段：真实存在、类型正确、且在 SQL 中唯一出现。"""
    if not source_filters:
        return
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.ParseError as exc:
        raise ValueError("查询 SQL 无法解析，不能配置源表筛选字段。") from exc
    tables = [item for item in schema if isinstance(item, dict)]
    referenced_tables = list(query.find_all(sqlglot.exp.Table))
    seen_fields = set()
    for item in source_filters:
        if item.field in seen_fields:
            raise ValueError(f"源表筛选字段重复：{item.field}")
        seen_fields.add(item.field)
        # 字段必须是 table.column 形式
        parts = item.field.split(".")
        if len(parts) != 2:
            raise ValueError(f"源表筛选字段必须使用 table.column 格式：{item.field}")
        table_name, column_name = parts
        # 字段必须真实存在于当前 Schema
        table = next((entry for entry in tables if entry.get("name", "").casefold() == table_name.casefold()), None)
        column = next((
            entry for entry in (table or {}).get("columns", [])
            if entry.get("name", "").casefold() == column_name.casefold()
        ), None)
        if not table or not column:
            raise ValueError(f"源表字段不存在于当前 Schema：{item.field}")
        # 只接受日期字段，且操作符只能是 between（时间范围）
        if item.kind != "date" or not _is_source_date_column(column):
            raise ValueError(f"源表筛选字段必须是日期或时间字段：{item.field}")
        if set(item.operators) != {"between"}:
            raise ValueError(f"源表日期筛选只支持时间范围：{item.field}")
        # 表必须在 SQL 里恰好出现一次，否则加 WHERE 条件会产生歧义
        matches = [
            entry for entry in referenced_tables
            if entry.name.casefold() == table_name.casefold()
        ]
        if len(matches) != 1:
            raise ValueError(f"源表字段未唯一出现在查询 SQL 中：{item.field}")


def _saved_view_source(view, request, engine, filter_dsl=None, base_sql=None):
    """按用户确认的筛选规则构造查询，并单独传入筛选值，避免值被当作 SQL 执行。"""
    dialect = engine.dialect.name
    # 外层查询统一用带转义的 saved_view 别名指代子查询
    alias = engine.dialect.identifier_preparer.quote_identifier("saved_view")
    # 直接复用运行接口已经过安全校验的 SQL；其他调用方未传入时再自行校验
    if base_sql is None:
        base_sql = _saved_view_base_sql(
            view["sql"], BusinessQuerySpec.model_validate(view["query_spec"]),
            dialect, min(get_settings().query_max_rows, 1000),
        )
    conditions = []  # 外层 WHERE 的各个条件片段，最后用 AND 连接
    parameters = {}  # 绑定参数字典：筛选值不拼进 SQL 文本，运行时单独传入
    if request.search:
        # 全文检索：对每个输出列做 LIKE，任一列命中即算匹配（OR 连接）
        search_fields = [
            f"CAST({alias}.{engine.dialect.identifier_preparer.quote_identifier(column)} AS VARCHAR) LIKE :_search"
            for column in view["columns"]
        ]
        if search_fields:
            conditions.append("(" + " OR ".join(search_fields) + ")")
            # LIKE 的 % 通配符写在参数值里，检索词本身作为绑定参数传入
            parameters["_search"] = f"%{request.search}%"
    filter_dsl = filter_dsl or _saved_view_filter_dsl(view, dialect, get_schema())
    filter_fields = {item.field: item for item in filter_dsl.filters}
    # 普通输出列筛选：先确认字段和操作符都在 DSL 允许范围内，再按类型生成条件
    for index, item in enumerate(request.filters):
        definition = filter_fields.get(item.field)
        if not definition:
            raise ValueError(f"筛选字段未配置在 DSL 中：{item.field}")
        if item.operator not in definition.operators:
            raise ValueError(f"筛选操作符未配置在 DSL 中：{item.field} {item.operator}")
        field = f"{alias}.{engine.dialect.identifier_preparer.quote_identifier(item.field)}"
        parameter = f"_filter_{index}"  # 每个条件一个独立参数名，避免互相覆盖
        kind = view.get("column_kinds", {}).get(item.field, "text")
        if item.operator == "contains":
            # 包含匹配：把列转成文本后 LIKE
            conditions.append(f"CAST({field} AS VARCHAR) LIKE :{parameter}")
            parameters[parameter] = f"%{item.value}%"
        elif item.operator == "equals":
            # 等值：数字列按 DECIMAL 比较，其他列按文本比较
            if kind == "number":
                parameters[parameter] = str(_parse_decimal_filter(item.value))
                conditions.append(f"CAST({field} AS DECIMAL) = CAST(:{parameter} AS DECIMAL)")
            else:
                conditions.append(f"CAST({field} AS VARCHAR) = :{parameter}")
                parameters[parameter] = item.value
        else:
            # gte/lte 比较：数字按 DECIMAL；日期用字符串比较（ISO 格式可直接比大小），
            # 纯日期作上界时补 T\uffff 把当天所有时刻包含进来（整日包含）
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
        # 兼容旧字段：单个 date_range 并入列表统一处理
        date_ranges.append(request.date_range)
    source_filter_fields = {item.field: item for item in filter_dsl.source_filters}
    output_date_fields = {
        item.field for item in filter_dsl.filters
        if item.kind == "date" and "between" in item.operators
    }
    # 日期范围分两类：源表字段在聚合前过滤原始数据（保持结果聚合粒度），
    # 输出列字段在聚合后过滤结果行
    source_date_ranges = []
    output_date_ranges = []
    for date_range in date_ranges:
        if date_range.field in source_filter_fields:
            source_date_ranges.append(date_range)
        elif date_range.field in output_date_fields:
            output_date_ranges.append(date_range)
        else:
            raise ValueError(f"日期字段未配置在 DSL 中：{date_range.field}")
    # 源表日期条件用 SQLGlot 改写进子查询内部（聚合前生效）
    base_sql, source_parameters = _apply_source_date_ranges(
        base_sql, source_date_ranges, source_filter_fields, dialect
    )
    parameters.update(source_parameters)
    # 把改写后的基础 SQL 包成子查询，外层再叠加筛选/排序/分页
    source = f"FROM ({base_sql}) AS {alias}"
    # 输出列的日期范围加在外层 WHERE（聚合后生效）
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
            # 结束日期补 T\uffff：大于当天任意时刻的完整时间戳，实现整日包含
            parameters[parameter] = f"{date_range.end.isoformat()}T\uffff"
    # 所有条件用 AND 连接；没有任何条件时不加 WHERE
    where_sql = " WHERE " + " AND ".join(conditions) if conditions else ""
    return source, where_sql, parameters


def _apply_source_date_ranges(sql, date_ranges, source_filter_fields, dialect):
    """把日期筛选加在统计前，按原始数据筛选，同时保留查询原有的分组方式。"""
    if not date_ranges:
        return sql, {}
    # 解析成 AST 后逐个把日期条件追加到 WHERE，不改动 SELECT/GROUP BY 等结构
    query = sqlglot.parse_one(sql, read=dialect)
    table_nodes = list(query.find_all(sqlglot.exp.Table))
    parameters = {}
    for index, date_range in enumerate(date_ranges):
        definition = source_filter_fields.get(date_range.field)
        if not definition or definition.kind != "date" or "between" not in definition.operators:
            raise ValueError(f"源表日期字段未配置在 DSL 中：{date_range.field}")
        table_name, column_name = date_range.field.split(".")
        # 目标表必须在查询里恰好出现一次，否则条件会作用到错误来源
        matches = [item for item in table_nodes if item.name.casefold() == table_name.casefold()]
        if len(matches) != 1:
            raise ValueError(f"源表日期字段未唯一出现在查询 SQL 中：{date_range.field}")
        source_table = matches[0].alias_or_name
        # 构造指向该表该列的 AST 节点
        column = sqlglot.exp.column(column_name, table=source_table)
        predicates = []
        if date_range.start:
            parameter = f"_source_date_{index}_start"
            parameters[parameter] = date_range.start.isoformat()
            # 用占位符节点生成 “列 >= :参数” 的 AST 片段，值仍走绑定参数
            predicates.append(sqlglot.exp.GTE(
                this=column.copy(), expression=sqlglot.exp.Placeholder(this=parameter)
            ))
        if date_range.end:
            parameter = f"_source_date_{index}_end"
            parameters[parameter] = f"{date_range.end.isoformat()}T\uffff"
            predicates.append(sqlglot.exp.LTE(
                this=column.copy(), expression=sqlglot.exp.Placeholder(this=parameter)
            ))
        # 多个谓词（起止范围）用 AND 组合成一个条件表达式
        condition = predicates[0]
        for predicate in predicates[1:]:
            condition = sqlglot.exp.and_(condition, predicate)
        # copy=False：直接在原 AST 上追加 WHERE，省去多余拷贝
        query = query.where(condition, copy=False)
    return query.sql(dialect=dialect), parameters


def _parse_decimal_filter(value):
    """把筛选值解析成精确十进制数；非数字或 NaN/Infinity 一律拒绝。"""
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("数值筛选请输入有效数字。") from exc
    # Decimal("NaN")/Decimal("Infinity") 能构造成功但不合法，需要单独排除
    if not parsed.is_finite():
        raise ValueError("数值筛选请输入有效数字。")
    return parsed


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


# 历史查询路由：返回最近执行过的查询记录（成功与失败都会被记录）。
# limit 是 URL 查询参数（如 ?limit=20）：Query 约束默认 20、范围 1~100，
# 超出范围时 FastAPI 自动返回 422 校验错误，无需手写检查
@app.get("/api/v1/history")
def history(limit: int = Query(default=20, ge=1, le=100)) -> dict:
    return {"items": get_history(limit)}
