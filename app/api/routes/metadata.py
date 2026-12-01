from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.domain.prompts import describe_prompts
from app.domain.query_registry import get_catalog
from app.domain.schemas import (
    ExcelExportRequest,
)
from app.domain.semantic_layer import get_semantic_catalog
from app.harness.observability import (
    get_trace_store,
)
from app.infrastructure.database import get_schema, refresh_schema
from app.infrastructure.excel_export import create_workbook
from app.infrastructure.history import get_history
from app.tools import get_tool_runtime

router = APIRouter()
FRONTEND_PATH = Path(__file__).resolve().parents[2] / "static" / "index.html"

@router.get("/", include_in_schema=False)
def frontend() -> FileResponse:
    # FileResponse 负责读取磁盘文件并作为响应体发回，前端所有交互都在这个页面完成
    return FileResponse(FRONTEND_PATH)


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.get("/api/v1/tools")
def list_tools() -> dict:
    """Expose model-safe tool definitions for debugging and governance."""

    return {"tools": get_tool_runtime().describe()}


@router.get("/api/v1/runtime")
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


@router.get("/api/v1/traces")
def list_recent_traces(limit: int = Query(default=20, ge=1, le=100)) -> dict:
    """List recent metadata-only traces from the in-memory window."""

    return {"traces": get_trace_store().list_recent(limit)}


@router.get("/api/v1/traces/{trace_id}")
def get_run_trace(trace_id: str) -> dict:
    """Return metadata-only events for a recent request trace."""

    trace = get_trace_store().get(trace_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="Trace 不存在或已超出内存保留窗口。")
    return trace.to_dict()


@router.post("/api/v1/export/xlsx")
def export_xlsx(request: ExcelExportRequest) -> Response:
    # ExcelExportRequest 是 Pydantic 模型：FastAPI 自动把 JSON 请求体解析并校验成对象。
    # model_dump() 把每张工作表转成普通字典，再交给 excel_export 模块生成工作簿二进制
    workbook = create_workbook([sheet.model_dump() for sheet in request.sheets])
    return Response(
        content=workbook,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="text2sql-results.xlsx"'},
    )


@router.get("/api/v1/schema")
def schema() -> dict:
    try:
        return {"tables": get_schema()}
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503, detail="无法读取数据库 Schema，请检查数据库连接。"
        ) from exc


@router.post("/api/v1/schema/refresh")
def refresh_database_schema() -> dict:
    """手动重新扫描数据库结构并更新缓存。"""
    try:
        return {"tables": refresh_schema()}
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503, detail="无法刷新数据库 Schema，请检查数据库连接。"
        ) from exc


@router.get("/api/v1/catalog")
def catalog() -> dict:
    return {"registry": get_catalog(), "semantic": get_semantic_catalog()}


@router.get("/api/v1/history")
def history(limit: int = Query(default=20, ge=1, le=100)) -> dict:
    return {"items": get_history(limit)}
