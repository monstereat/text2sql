"""FastAPI application, request middleware, and route registration."""

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes import metadata, query, saved_views
from app.harness.observability import (
    get_trace_store,
    reset_current_trace,
    set_current_trace,
    trace_event,
)
from app.infrastructure.database import refresh_schema

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Warm the database Schema cache once when the application starts."""
    try:
        refresh_schema()
    except SQLAlchemyError:
        logger.exception("应用启动时读取数据库 Schema 失败；后续 Schema 请求会重试。")
    yield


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
