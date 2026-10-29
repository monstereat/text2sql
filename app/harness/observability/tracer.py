"""Small in-process trace layer with run/span/event semantics.

This is deliberately dependency-light. It records metadata and content hashes,
not prompts or result rows, so traces can be exposed for debugging without
copying sensitive payloads. Production deployments can forward the same event
shape to OpenTelemetry later.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.config import get_settings

logger = logging.getLogger(__name__)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class TraceSpan:
    """One completed or in-flight span in a request trace."""

    span_id: str
    name: str
    kind: str
    parent_span_id: str | None
    started_at: str
    status: str = "running"
    ended_at: str | None = None
    duration_ms: int | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "name": self.name,
            "kind": self.kind,
            "status": self.status,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_ms": self.duration_ms,
            "attributes": self.attributes,
        }


@dataclass
class RunTrace:
    """A bounded request-level trace with an in-memory event timeline."""

    trace_id: str
    route: str
    method: str
    started_at: str
    status: str = "running"
    ended_at: str | None = None
    duration_ms: int | None = None
    events: list[TraceSpan] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "route": self.route,
            "method": self.method,
            "status": self.status,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_ms": self.duration_ms,
            "attributes": self.attributes,
            "events": [event.to_dict() for event in self.events],
        }


class JsonlTraceSink:
    """Append-only, opt-in persistence for metadata-only traces."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def append(self, trace: RunTrace) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(trace.to_dict(), ensure_ascii=False, default=str)
        with self._lock, self.path.open("a", encoding="utf-8") as output:
            output.write(line + "\n")

    def get(self, trace_id: str, max_lines: int = 10000) -> RunTrace | None:
        if not self.path.exists():
            return None
        with self._lock, self.path.open(encoding="utf-8") as source:
            recent_lines = deque(source, maxlen=max_lines)
        for line in reversed(recent_lines):
            try:
                payload = json.loads(line)
            except (TypeError, ValueError):
                continue
            if payload.get("trace_id") == trace_id:
                try:
                    return RunTrace(
                        trace_id=payload["trace_id"],
                        route=str(payload.get("route", "")),
                        method=str(payload.get("method", "")),
                        started_at=str(payload.get("started_at", "")),
                        status=str(payload.get("status", "unknown")),
                        ended_at=payload.get("ended_at"),
                        duration_ms=payload.get("duration_ms"),
                        events=[TraceSpan(**event) for event in payload.get("events", [])],
                        attributes=payload.get("attributes", {}),
                    )
                except (KeyError, TypeError, ValueError):
                    continue
        return None


class TraceStore:
    """Thread-safe bounded store for recent traces with optional durable sink."""

    def __init__(self, max_runs: int = 200, sink: JsonlTraceSink | None = None) -> None:
        self.max_runs = max(10, int(max_runs))
        self._runs: OrderedDict[str, RunTrace] = OrderedDict()
        self._lock = threading.Lock()
        self._sink = sink

    def start(self, *, trace_id: str, route: str, method: str) -> RunTrace:
        trace = RunTrace(
            trace_id=trace_id,
            route=route,
            method=method,
            started_at=_utc_now(),
        )
        with self._lock:
            self._runs[trace_id] = trace
            self._runs.move_to_end(trace_id)
            while len(self._runs) > self.max_runs:
                self._runs.popitem(last=False)
        return trace

    def finish(self, trace_id: str, *, status: str, duration_ms: int) -> None:
        with self._lock:
            trace = self._runs.get(trace_id)
            if trace is None:
                return
            trace.status = status
            trace.ended_at = _utc_now()
            trace.duration_ms = duration_ms
            model_events = [event for event in trace.events if event.kind == "model"]
            tool_events = [
                event
                for event in trace.events
                if event.kind == "tool" and event.name.startswith("tool.") and event.name != "tool.state"
            ]
            total_tokens = 0
            for event in model_events:
                usage = event.attributes.get("usage")
                if isinstance(usage, dict) and isinstance(usage.get("total_tokens"), int):
                    total_tokens += usage["total_tokens"]
            trace.attributes.update(
                {
                    "model_calls": len(model_events),
                    "tool_calls": len(tool_events),
                    "total_tokens": total_tokens,
                    "error_events": sum(1 for event in trace.events if event.status == "error"),
                    "event_count": len(trace.events),
                }
            )
            self._runs.move_to_end(trace_id)
            sink = self._sink
        if sink is not None:
            try:
                sink.append(trace)
            except OSError:
                logger.exception("持久化 Trace 失败；内存 Trace 仍可查询。")

    def get(self, trace_id: str) -> RunTrace | None:
        with self._lock:
            trace = self._runs.get(trace_id)
            sink = self._sink
        if trace is not None:
            return trace
        if sink is not None:
            try:
                return sink.get(trace_id)
            except OSError:
                logger.exception("读取持久化 Trace 失败。")
        return None

    def list_recent(self, limit: int = 20) -> list[dict[str, object]]:
        with self._lock:
            finished = [trace for trace in self._runs.values() if trace.status != "running"]
            traces = finished[-max(1, int(limit)) :]
        return [
            {
                "trace_id": trace.trace_id,
                "route": trace.route,
                "method": trace.method,
                "status": trace.status,
                "started_at": trace.started_at,
                "duration_ms": trace.duration_ms,
                "attributes": trace.attributes,
            }
            for trace in reversed(traces)
        ]

    def clear(self) -> None:
        with self._lock:
            self._runs.clear()


_active_trace: ContextVar[RunTrace | None] = ContextVar("active_trace", default=None)
_active_span: ContextVar[TraceSpan | None] = ContextVar("active_span", default=None)
_trace_store: TraceStore | None = None


def get_trace_store() -> TraceStore:
    """Return the process trace store, lazily configuring optional JSONL output."""

    global _trace_store
    if _trace_store is None:
        settings = get_settings()
        trace_log_path = str(getattr(settings, "trace_log_path", "") or "").strip()
        _trace_store = TraceStore(
            max_runs=getattr(settings, "trace_max_runs", 200),
            sink=JsonlTraceSink(trace_log_path) if trace_log_path else None,
        )
    return _trace_store


def get_current_trace() -> RunTrace | None:
    return _active_trace.get()


def set_current_trace(trace: RunTrace | None):
    return _active_trace.set(trace)


def reset_current_trace(token) -> None:
    _active_trace.reset(token)


def trace_event(name: str, *, kind: str = "event", **attributes: Any) -> None:
    """Append a zero-duration event to the active trace when one exists."""

    trace = _active_trace.get()
    if trace is None:
        return
    parent = _active_span.get()
    now = _utc_now()
    span = TraceSpan(
        span_id=uuid4().hex,
        name=name,
        kind=kind,
        parent_span_id=parent.span_id if parent else None,
        started_at=now,
        status=str(attributes.pop("status", "ok")),
        ended_at=now,
        duration_ms=0,
        attributes=attributes,
    )
    trace.events.append(span)


class SpanHandle:
    """Mutable handle returned by ``trace_span`` for late attributes."""

    def __init__(self, span: TraceSpan | None) -> None:
        self._span = span

    def set(self, key: str, value: Any) -> None:
        if self._span is not None:
            self._span.attributes[key] = value


@contextmanager
def trace_span(name: str, *, kind: str = "step", **attributes: Any) -> Iterator[SpanHandle]:
    """Record one span; nested spans receive a parent/child relationship."""

    trace = _active_trace.get()
    if trace is None:
        yield SpanHandle(None)
        return

    parent = _active_span.get()
    span = TraceSpan(
        span_id=uuid4().hex,
        name=name,
        kind=kind,
        parent_span_id=parent.span_id if parent else None,
        started_at=_utc_now(),
        attributes=dict(attributes),
    )
    trace.events.append(span)
    token = _active_span.set(span)
    started = time.perf_counter()
    try:
        yield SpanHandle(span)
        span.status = "ok"
    except Exception as exc:
        span.status = "error"
        span.attributes.setdefault("error_type", type(exc).__name__)
        span.attributes.setdefault("error", str(exc)[:300])
        raise
    finally:
        span.ended_at = _utc_now()
        span.duration_ms = round((time.perf_counter() - started) * 1000)
        _active_span.reset(token)
