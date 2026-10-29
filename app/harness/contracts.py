"""Shared, dependency-light contracts used across the harness."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class TrustLevel(StrEnum):
    """Trust attached to content before it enters a model context."""

    SYSTEM = "system"
    POLICY = "policy"
    USER = "user"
    TOOL = "tool"
    UNTRUSTED = "untrusted"


class ContextKind(StrEnum):
    """The seven context types from the Context Engineering guide."""

    SYSTEM_PROMPT = "system_prompt"
    RELATED_CONTEXT = "related_context"
    USER_MEMORY = "user_memory"
    TOOL = "tool"
    CONVERSATION_HISTORY = "conversation_history"
    STRUCTURED_OUTPUT = "structured_output"
    USER_INPUT = "user_input"


class ToolExecutionState(StrEnum):
    """Observable lifecycle states for one tool invocation."""

    VALIDATING = "validating"
    AWAITING_APPROVAL = "awaiting_approval"
    SCHEDULED = "scheduled"
    EXECUTING = "executing"
    SUCCESS = "success"
    ERROR = "error"
    CANCELLED = "cancelled"


class ModelErrorCategory(StrEnum):
    """Stable model error classes used for retry and user-facing fallbacks."""

    AUTH = "auth"
    RATE_LIMIT = "rate_limit"
    TIMEOUT = "timeout"
    UPSTREAM = "upstream"
    INVALID_OUTPUT = "invalid_output"
    CONFIG = "config"
    UNKNOWN = "unknown"


class ToolRisk(StrEnum):
    """Risk class for deterministic tools exposed to the runtime."""

    READ_ONLY = "read_only"
    WRITE = "write"
    EXTERNAL = "external"


@dataclass(frozen=True)
class ContextSource:
    """A bounded context fragment with provenance and explicit trust level.

    Only the system prompt is rendered as a system message. Everything else is
    treated as data, even when it comes from the application's own database.
    """

    name: str
    content: str
    trust: TrustLevel = TrustLevel.TOOL
    priority: int = 0
    required: bool = False
    ref: str | None = None
    kind: ContextKind = ContextKind.RELATED_CONTEXT
    protected: bool = False


@dataclass
class ModelCallResult:
    """Normalized result of one LangChain chat-model invocation."""

    content: str
    model: str
    prompt_version: str
    latency_ms: int
    provider: str = "unknown"
    model_role: str = "default"
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
