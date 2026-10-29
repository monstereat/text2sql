"""Deterministic tool registry and policy boundary.

A model never receives a Python callable or database engine. It can only
produce a proposed action; application code selects an allowlisted tool,
validates its structured input, applies policy, and records the call.
"""

from __future__ import annotations

import hashlib
import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.harness.contracts import ToolExecutionState, ToolRisk
from app.harness.observability import trace_event, trace_span
from app.harness.storage.artifacts import ArtifactStore


class ToolPolicyError(Exception):
    """Raised when a tool is unknown, not allowlisted, or too risky."""


class ToolInputError(ValueError):
    """Raised when model-produced arguments fail the tool schema."""


@dataclass
class ToolContext:
    """Trusted dependencies supplied by application code, never by the model."""

    engine: Any | None = None
    actor_id: str | None = None
    session_id: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolSpec:
    """Metadata that makes a tool independently governable and auditable."""

    name: str
    description: str
    input_model: type[BaseModel]
    risk: ToolRisk = ToolRisk.READ_ONLY
    timeout_seconds: float = 30.0
    version: str = "1.0.0"
    category: str = "database"
    concurrency_safe: bool = False
    requires_approval: bool = False


@dataclass
class _RegisteredTool:
    spec: ToolSpec
    handler: Callable[[Any, ToolContext], Any]


class ToolRuntime:
    """Allowlisted synchronous tool execution with schema and policy checks."""

    def __init__(self) -> None:
        self._tools: dict[str, _RegisteredTool] = {}
        self._artifact_store: ArtifactStore | None = None
        self._artifact_store_loaded = False

    def _get_artifact_store(self) -> ArtifactStore | None:
        if not self._artifact_store_loaded:
            settings = get_settings()
            artifact_dir = str(getattr(settings, "artifact_dir", "") or "").strip()
            self._artifact_store = ArtifactStore(artifact_dir) if artifact_dir else None
            self._artifact_store_loaded = True
        return self._artifact_store

    def register(self, spec: ToolSpec, handler: Callable[[Any, ToolContext], Any]) -> None:
        if spec.name in self._tools:
            raise ValueError(f"工具已注册：{spec.name}")
        self._tools[spec.name] = _RegisteredTool(spec=spec, handler=handler)

    def list_specs(self) -> list[ToolSpec]:
        return [entry.spec for entry in self._tools.values()]

    def invoke(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        context: ToolContext | None = None,
        allow_untrusted_risk: bool = False,
    ) -> Any:
        """Validate and execute an allowlisted tool.

        Model-facing call sites leave ``allow_untrusted_risk`` false. Any future
        write or external tool must pass an explicit policy and approval layer
        before it can be enabled.
        """

        registered = self._tools.get(name)
        if registered is None:
            raise ToolPolicyError(f"未注册的工具：{name}")
        policy_mode = str(getattr(get_settings(), "tool_policy_mode", "read_only")).casefold()
        trace_event(
            "tool.state",
            kind="tool",
            tool_name=name,
            state=ToolExecutionState.VALIDATING.value,
            policy_mode=policy_mode,
        )
        if policy_mode == "deny_all":
            raise ToolPolicyError("当前工具策略为 deny_all，所有工具调用均被拒绝。")
        allowlist = {
            item.strip()
            for item in str(getattr(get_settings(), "tool_allowlist", "")).split(",")
            if item.strip()
        }
        if allowlist and name not in allowlist:
            raise ToolPolicyError(f"工具 {name} 不在当前 allowlist 中。")
        risk_allowed = (
            policy_mode == "auto"
            or registered.spec.risk is ToolRisk.READ_ONLY
            or allow_untrusted_risk
        )
        if not risk_allowed:
            raise ToolPolicyError(f"工具 {name} 需要显式授权，当前请求未获授权。")
        if registered.spec.requires_approval and policy_mode != "auto":
            trace_event(
                "tool.state",
                kind="tool",
                tool_name=name,
                state=ToolExecutionState.AWAITING_APPROVAL.value,
                status="blocked",
            )
            raise ToolPolicyError(f"工具 {name} 需要人工审批，当前运行时无审批通道。")
        try:
            validated = registered.spec.input_model.model_validate(arguments)
        except ValidationError as exc:
            detail = "; ".join(
                f"{'.'.join(str(part) for part in error.get('loc', []))}: "
                f"{error.get('msg', 'invalid')}"
                for error in exc.errors(include_input=False)
            )
            trace_event(
                "tool.state",
                kind="tool",
                tool_name=name,
                state=ToolExecutionState.ERROR.value,
                error_type="ToolInputError",
                status="error",
            )
            raise ToolInputError(f"工具参数无效：{detail}") from exc

        trace_event(
            "tool.state",
            kind="tool",
            tool_name=name,
            state=ToolExecutionState.SCHEDULED.value,
            concurrency_safe=registered.spec.concurrency_safe,
        )
        args_hash = hashlib.sha256(
            json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        with trace_span(
            f"tool.{name}",
            kind="tool",
            tool_name=name,
            risk=registered.spec.risk.value,
            args_hash=args_hash,
        ) as span:
            trace_event(
                "tool.state",
                kind="tool",
                tool_name=name,
                state=ToolExecutionState.EXECUTING.value,
            )
            try:
                result = registered.handler(validated, context or ToolContext())
                if inspect.isawaitable(result):
                    raise TypeError("ToolRuntime.invoke 只支持同步工具。")
            except Exception as exc:
                trace_event(
                    "tool.state",
                    kind="tool",
                    tool_name=name,
                    state=ToolExecutionState.ERROR.value,
                    error_type=type(exc).__name__,
                    status="error",
                )
                span.set("error_type", type(exc).__name__)
                raise
            trace_event(
                "tool.state",
                kind="tool",
                tool_name=name,
                state=ToolExecutionState.SUCCESS.value,
            )
            span.set("result_type", type(result).__name__)
            serializable = (
                result.model_dump(mode="json") if isinstance(result, BaseModel) else result
            )
            try:
                result_size = len(json.dumps(serializable, ensure_ascii=False, default=str))
            except (TypeError, ValueError):
                result_size = None
            span.set("result_size_chars", result_size)
            threshold = getattr(get_settings(), "tool_output_max_chars", 8000)
            if result_size is not None and result_size > threshold:
                artifact_store = self._get_artifact_store()
                if artifact_store is not None:
                    try:
                        artifact = artifact_store.write_json(name, serializable)
                    except OSError:
                        span.set("artifact_write_error", True)
                    else:
                        span.set("output_externalized", True)
                        span.set("artifact_ref", artifact.to_dict())
                else:
                    span.set("output_externalized", False)
            return result

    def describe(self) -> list[dict[str, Any]]:
        """Return model-safe tool metadata without callables or credentials."""

        settings = get_settings()
        output_threshold = getattr(settings, "tool_output_max_chars", 8000)
        artifact_enabled = bool(str(getattr(settings, "artifact_dir", "") or "").strip())
        policy_mode = str(getattr(settings, "tool_policy_mode", "read_only")).casefold()
        return [
            {
                "name": entry.spec.name,
                "description": entry.spec.description,
                "input_schema": entry.spec.input_model.model_json_schema(),
                "risk": entry.spec.risk.value,
                "version": entry.spec.version,
                "category": entry.spec.category,
                "read_only": entry.spec.risk is ToolRisk.READ_ONLY,
                "concurrency_safe": entry.spec.concurrency_safe,
                "requires_approval": entry.spec.requires_approval,
                "output_externalization_threshold": output_threshold,
                "artifact_persistence": artifact_enabled,
                "policy_mode": policy_mode,
            }
            for entry in self._tools.values()
        ]
