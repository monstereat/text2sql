"""FastAPI application, request middleware, and route registration."""

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes import metadata, query, saved_views
from app.api.routes.query import query as query_route
from app.config import get_settings
from app.domain.schemas import QueryRequest
from app.harness.observability import (
    get_trace_store,
    reset_current_trace,
    set_current_trace,
    trace_event,
)
from app.infrastructure.database import refresh_schema
from app.infrastructure.wecom_aibot import WeComAibotClient, WeComQueryError

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Warm the database Schema cache once when the application starts."""
    try:
        refresh_schema()
    except SQLAlchemyError:
        logger.exception("应用启动时读取数据库 Schema 失败；后续 Schema 请求会重试。")
    settings = get_settings()

    async def handle_wecom_query(question: str, session_id: str):
        try:
            return await query_route(
                QueryRequest(question=question, session_id=session_id)
            )
        except HTTPException as error:
            raise WeComQueryError from error

    wecom_bot = WeComAibotClient(
        bot_id=settings.wecom_bot_id,
        secret=settings.wecom_bot_secret,
        allowed_user_ids=settings.wecom_allowed_user_ids,
        ws_url=settings.wecom_bot_ws_url,
        autostart=settings.wecom_aibot_autostart,
        query_handler=handle_wecom_query,
        group_poll_enabled=getattr(settings, "wecom_group_poll_enabled", False),
        group_poll_chat_ids=getattr(settings, "wecom_group_poll_chat_ids", ""),
        group_poll_interval_seconds=getattr(
            settings, "wecom_group_poll_interval_seconds", 10
        ),
        cli_command=getattr(settings, "wecom_cli_command", "wecom-cli"),
        cli_config_dir=getattr(settings, "wecom_cli_config_dir", ""),
    )
    wecom_bot.start()
    try:
        yield
    finally:
        await wecom_bot.stop()


app = FastAPI(title="Text2SQL API", version="0.4.0", lifespan=lifespan)
app.include_router(metadata.router)
app.include_router(query.router)
app.include_router(saved_views.router)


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
