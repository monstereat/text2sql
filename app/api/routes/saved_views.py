import json
import logging
import time

from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes.saved_view_filters import (
    compile_filter_dsl,
    compile_saved_view_filter_values,
    default_filter_dsl,
    saved_view_filter_dsl,
    validate_confirmed_filter_dsl,
)
from app.api.routes.saved_view_query import (
    saved_view_base_sql,
    saved_view_schema_signature,
    saved_view_source,
    validated_saved_view_query,
)
from app.api.routes.sql_execution import execute_readonly_via_tool
from app.config import get_settings
from app.domain.page_dsl import (
    default_saved_view_page_dsl,
    page_dsl_for_saved_view,
    validate_saved_view_page_dsl,
)
from app.domain.schemas import (
    BusinessInsights,
    BusinessQuerySpec,
    SavedViewAskRequest,
    SavedViewCreate,
    SavedViewFilterPreviewRequest,
    SavedViewRunRequest,
    SavedViewRunResponse,
    SavedViewSummary,
)
from app.domain.sql_guard import SQLValidationError, validate_select
from app.infrastructure.database import get_query_engine, get_schema
from app.infrastructure.query_executor import UnsupportedDialectError
from app.infrastructure.saved_views import SavedViewNotFound, create_view, get_view, list_views
from app.workflows.insights import (
    generate_business_insights,
)
from app.workflows.text2sql import (
    Text2SQLError,
    generate_saved_view_filter_values,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/api/v1/saved-views", response_model=list[SavedViewSummary])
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


@router.post("/api/v1/saved-views", response_model=SavedViewSummary)
async def create_saved_view(request: SavedViewCreate) -> dict:
    """把一条通过安全/语义校验的查询保存为常用视图，并固化筛选配置（DSL）。"""
    engine = get_query_engine()
    settings = get_settings()
    try:
        # 第一步：对提交的 SQL 做安全校验、语义校验并真实只读执行一遍，
        # 拿到输出列和各列类型；任何一步失败都不能保存
        safe_sql, columns, kinds = validated_saved_view_query(request, engine, settings)
        # 自然语言筛选描述只用于展示；运行时真正生效的是结构化的 filter_dsl
        filter_description = (request.filter_description or "").strip()
        if request.filter_dsl:
            # 分支一：前端已展示过 DSL 预览且用户确认过，这里回验该 DSL 是否合法
            filter_dsl = validate_confirmed_filter_dsl(
                request.filter_dsl, columns, kinds, safe_sql, engine.dialect.name, get_schema()
            )
        elif filter_description:
            # 分支二：只有自然语言描述 → 调模型解析成 DSL（前端须先预览确认后再保存）
            filter_dsl = await compile_filter_dsl(
                filter_description, request.question, columns, kinds
            )
        else:
            # 分支三：没有配置筛选 → 按输出列生成默认 DSL（前 12 列都可筛）
            filter_dsl = default_filter_dsl(columns, kinds)
        schema_signature = saved_view_schema_signature(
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


@router.post("/api/v1/saved-views/filter-preview")
async def preview_saved_view_filters(request: SavedViewFilterPreviewRequest) -> dict:
    """把自然语言筛选描述解析成 DSL 预览，供用户确认后再决定是否保存。"""
    engine = get_query_engine()
    settings = get_settings()
    try:
        # 复用保存路由的校验逻辑（但不落盘），拿到查询的输出列和各列类型
        _, columns, kinds = validated_saved_view_query(request, engine, settings)
        # 调用模型解析描述；模型只能引用真实输出列，见 _compile_filter_dsl 的二次校验
        filter_dsl = await compile_filter_dsl(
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


@router.post(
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
        safe_sql = saved_view_base_sql(view["sql"], query_spec, engine.dialect.name, row_limit)
        # 先检查保存时记录的源表结构，再校验 DSL，确保结构变化时返回明确的重存提示。
        saved_signature = view.get("schema_signature")
        if saved_signature is not None and saved_view_schema_signature(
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
        filter_dsl = saved_view_filter_dsl(view, engine.dialect.name, tables)
        # 新版页面 DSL 带有布局和动作；老视图会在这里由筛选 DSL 临时补出默认页面。
        page_dsl = page_dsl_for_saved_view(view, filter_dsl)
        # 3) 构造查询：基础 SQL 包成子查询，筛选条件加在外层（值全部走绑定参数）
        source, where_sql, parameters = saved_view_source(
            view, request, engine, filter_dsl, base_sql=safe_sql
        )
        # 4) 先查满足条件的总行数，前端分页器需要 total；COUNT 同样要过安全校验
        count_sql = validate_select(
            f"SELECT COUNT(*) AS total {source}{where_sql}", engine.dialect.name, 1
        )
        _, count_rows, _ = execute_readonly_via_tool(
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
        columns, rows, truncated = execute_readonly_via_tool(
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
            insight_columns, insight_rows, insight_truncated = execute_readonly_via_tool(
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


@router.post("/api/v1/saved-views/{view_id}/ask")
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
        filter_dsl = saved_view_filter_dsl(view, engine.dialect.name, get_schema())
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
        filters, date_ranges, search = compile_saved_view_filter_values(parsed, filter_dsl)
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
