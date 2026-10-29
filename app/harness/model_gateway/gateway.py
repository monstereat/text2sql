"""Unified LangChain model gateway.

All model calls in the application go through this adapter. It owns provider
construction, timeout/retry settings, response normalization, error classes,
and metadata capture. Domain modules still own their prompts and JSON schemas,
so a provider swap cannot silently change business validation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from functools import lru_cache
from typing import Any

from langchain_core.messages import BaseMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from app.config import get_settings
from app.harness.contracts import ModelCallResult, ModelErrorCategory
from app.harness.observability import trace_span


class ModelGatewayError(Exception):
    """A classified model failure safe for deterministic fallback handling."""

    def __init__(
        self,
        category: ModelErrorCategory,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.status_code = status_code


def _content_to_text(content: Any) -> str:
    """Normalize string or LangChain content-block responses to plain text."""

    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    raise ModelGatewayError(
        ModelErrorCategory.INVALID_OUTPUT,
        "模型返回了无法读取的内容格式。",
    )


def _extract_usage(message: Any) -> dict[str, int | None]:
    usage = getattr(message, "usage_metadata", None) or {}
    if not isinstance(usage, dict):
        usage = {}
    # ChatOpenAI commonly exposes input_tokens/output_tokens/total_tokens. Some
    # compatible providers use prompt_tokens/completion_tokens.
    input_tokens = usage.get("input_tokens", usage.get("prompt_tokens"))
    output_tokens = usage.get("output_tokens", usage.get("completion_tokens"))
    total_tokens = usage.get("total_tokens")
    return {
        "input_tokens": int(input_tokens) if isinstance(input_tokens, int) else None,
        "output_tokens": int(output_tokens) if isinstance(output_tokens, int) else None,
        "total_tokens": int(total_tokens) if isinstance(total_tokens, int) else None,
    }


def _classify_model_error(exc: Exception) -> ModelGatewayError:
    """Map provider/LangChain exceptions to a small stable policy enum."""

    name = type(exc).__name__.casefold()
    text = str(exc).casefold()
    status_code = getattr(exc, "status_code", None)
    if not isinstance(status_code, int):
        response = getattr(exc, "response", None)
        status_code = getattr(response, "status_code", None)

    if isinstance(exc, ModelGatewayError):
        return exc
    if isinstance(exc, (TimeoutError,)) or "timeout" in name or "timed out" in text:
        return ModelGatewayError(
            ModelErrorCategory.TIMEOUT,
            "模型调用超时，请稍后重试。",
            retryable=True,
            status_code=status_code if isinstance(status_code, int) else None,
        )
    if status_code == 400 and any(
        token in text
        for token in ("response_format", "json_object", "structured", "json_schema", "tool_choice")
    ):
        return ModelGatewayError(
            ModelErrorCategory.CONFIG,
            "模型服务不支持当前结构化输出参数，可回退到普通 JSON 文本模式。",
            retryable=False,
            status_code=400,
        )
    if status_code in {401, 403} or "authentication" in name or "permission" in name:
        return ModelGatewayError(
            ModelErrorCategory.AUTH,
            "模型鉴权失败，请检查 API Key 和访问权限。",
            retryable=False,
            status_code=status_code if isinstance(status_code, int) else None,
        )
    if status_code == 429 or "ratelimit" in name or "rate limit" in text:
        return ModelGatewayError(
            ModelErrorCategory.RATE_LIMIT,
            "模型服务触发限流，请稍后重试。",
            retryable=True,
            status_code=429,
        )
    if (
        (isinstance(status_code, int) and status_code >= 500)
        or "connection" in name
        or "apiconnection" in name
        or "internalserver" in name
    ):
        return ModelGatewayError(
            ModelErrorCategory.UPSTREAM,
            "模型服务暂时不可用，请稍后重试。",
            retryable=True,
            status_code=status_code if isinstance(status_code, int) else None,
        )
    if "json" in text or "output" in name:
        return ModelGatewayError(
            ModelErrorCategory.INVALID_OUTPUT,
            "模型返回结果格式不正确。",
            retryable=False,
        )
    return ModelGatewayError(
        ModelErrorCategory.UNKNOWN,
        "调用模型失败，请检查模型配置或服务状态。",
        retryable=False,
        status_code=status_code if isinstance(status_code, int) else None,
    )


_OPENAI_COMPATIBLE_PROVIDERS: dict[str, dict[str, str]] = {
    "openai": {"base_url": "https://api.openai.com/v1", "key_env": "OPENAI_API_KEY"},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "key_env": "OPENROUTER_API_KEY"},
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "key_env": "DEEPSEEK_API_KEY"},
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "key_env": "DASHSCOPE_API_KEY",
    },
    "ollama": {"base_url": "http://localhost:11434/v1", "key_env": ""},
    "lmstudio": {"base_url": "http://localhost:1234/v1", "key_env": ""},
}
_DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"


def _resolve_provider_settings(settings: Any) -> tuple[str, str, str]:
    """Resolve provider, base URL and key without hard-coding one vendor.

    Only OpenAI-compatible providers are supported by this adapter. A future
    Anthropic/Gemini adapter should be added as another gateway factory branch
    rather than leaking provider-specific message shapes into domain modules.
    """

    provider = str(getattr(settings, "llm_provider", "openai") or "openai").casefold()
    if provider not in _OPENAI_COMPATIBLE_PROVIDERS:
        supported = ", ".join(sorted(_OPENAI_COMPATIBLE_PROVIDERS))
        raise ModelGatewayError(
            ModelErrorCategory.CONFIG,
            f"暂不支持模型供应商 {provider}；当前可用的 OpenAI-compatible 供应商：{supported}。",
        )
    defaults = _OPENAI_COMPATIBLE_PROVIDERS[provider]
    configured_base = str(getattr(settings, "llm_base_url", "") or "").rstrip("/")
    if provider != "openai" and configured_base in {"", _DEFAULT_OPENAI_BASE_URL}:
        configured_base = defaults["base_url"]
    base_url = configured_base or defaults["base_url"]

    configured_key = str(getattr(settings, "llm_api_key", "") or "")
    key_env = defaults.get("key_env", "")
    api_key = configured_key or (os.environ.get(key_env, "") if key_env else "")
    if not api_key:
        if provider == "ollama":
            api_key = "not-required"
        elif provider == "lmstudio":
            api_key = "lm-studio"
        else:
            hint = f"或环境变量 {key_env}" if key_env else ""
            raise ModelGatewayError(
                ModelErrorCategory.CONFIG,
                f"供应商 {provider} 的 API Key 未配置，请在 LLM_API_KEY {hint} 中配置。",
            )
    return provider, base_url, api_key


def create_chat_model(settings: Any | None = None, *, model_name: str | None = None) -> ChatOpenAI:
    """Build the configured LangChain chat model through one factory."""

    settings = settings or get_settings()
    _provider, base_url, api_key = _resolve_provider_settings(settings)
    return ChatOpenAI(
        model=model_name or getattr(settings, "llm_model", "gpt-4o-mini"),
        api_key=api_key,
        base_url=base_url,
        temperature=0,
        timeout=getattr(settings, "llm_timeout_seconds", 30),
        max_tokens=getattr(settings, "llm_max_output_tokens", 2000),
        # LangChain performs bounded, provider-aware retries for transient
        # failures. Domain-level repair remains a separate, single-attempt path.
        max_retries=getattr(settings, "llm_max_retries", 2),
    )


class LangChainModelGateway:
    """Single internal contract around ``BaseChatModel.ainvoke``."""

    def __init__(
        self,
        *,
        settings: Any | None = None,
        chat_model: Any | None = None,
    ) -> None:
        self.settings = settings
        self._chat_model = chat_model
        self._models_by_name: dict[str, Any] = {}
        self._semaphore: asyncio.Semaphore | None = None

    def _get_semaphore(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            settings = self.settings or get_settings()
            self._semaphore = asyncio.Semaphore(
                int(getattr(settings, "llm_max_concurrency", 4))
            )
        return self._semaphore

    def _get_model(self, *, role: str = "default") -> Any:
        if self._chat_model is not None:
            return self._chat_model
        settings = self.settings or get_settings()
        if role == "planner":
            model_name = str(getattr(settings, "llm_planner_model", "") or "")
        elif role == "insight":
            model_name = str(getattr(settings, "llm_insight_model", "") or "")
        else:
            model_name = ""
        model_name = model_name or str(getattr(settings, "llm_model", "gpt-4o-mini"))
        model = self._models_by_name.get(model_name)
        if model is None:
            model = create_chat_model(settings, model_name=model_name)
            self._models_by_name[model_name] = model
        return model

    @staticmethod
    def _model_role_for_operation(operation: str) -> str:
        if operation == "text2sql.insight" or operation == "text2sql.insight_review":
            return "insight"
        if operation == "text2sql.plan":
            return "planner"
        return "default"

    async def ainvoke_text(
        self,
        messages: list[BaseMessage],
        *,
        prompt_version: str,
        operation: str,
        extra_metadata: dict[str, Any] | None = None,
        json_mode: bool | None = None,
    ) -> ModelCallResult:
        """Invoke a chat model and return normalized text plus usage metadata."""

        settings = self.settings or get_settings()
        model_role = self._model_role_for_operation(operation)
        model = self._get_model(role=model_role)
        provider = str(getattr(settings, "llm_provider", "openai") or "openai").casefold()
        use_json_mode = (
            bool(getattr(settings, "llm_json_mode", True))
            if json_mode is None
            else json_mode
        )
        call_model = model
        if use_json_mode:
            binder = getattr(model, "bind", None)
            if callable(binder):
                try:
                    # OpenAI-compatible JSON mode is an API-level guarantee that
                    # the returned content is valid JSON. Domains still validate
                    # the object with Pydantic before using it.
                    call_model = binder(response_format={"type": "json_object"})
                except (TypeError, ValueError):
                    call_model = model
        prompt_hash = hashlib.sha256(
            "\n".join(str(message.content) for message in messages).encode("utf-8")
        ).hexdigest()
        configured_model = str(getattr(model, "model_name", "") or "")
        model_name = configured_model or getattr(settings, "llm_model", type(model).__name__)
        with trace_span(
            "model.invoke",
            kind="model",
            operation=operation,
            prompt_version=prompt_version,
            model=model_name,
            prompt_hash=prompt_hash,
            message_count=len(messages),
            json_mode=use_json_mode,
            provider=provider,
            model_role=model_role,
            concurrency_limit=int(getattr(settings, "llm_max_concurrency", 4)),
        ) as span:
            import time

            queue_started = time.perf_counter()
            model_started = queue_started
            try:
                async with self._get_semaphore():
                    model_started = time.perf_counter()
                    response = await call_model.ainvoke(messages)
            except Exception as exc:
                classified = _classify_model_error(exc)
                if (
                    use_json_mode
                    and call_model is not model
                    and classified.category is ModelErrorCategory.CONFIG
                ):
                    # Some OpenAI-compatible providers reject response_format.
                    # Retry once without it instead of failing the whole task.
                    span.set("json_mode_fallback", True)
                    try:
                        async with self._get_semaphore():
                            response = await model.ainvoke(messages)
                    except Exception as retry_exc:
                        retry_classified = _classify_model_error(retry_exc)
                        span.set("error_category", retry_classified.category.value)
                        span.set("retryable", retry_classified.retryable)
                        raise retry_classified from retry_exc
                else:
                    span.set("error_category", classified.category.value)
                    span.set("retryable", classified.retryable)
                    raise classified from exc
            finished = time.perf_counter()
            latency_ms = round((finished - queue_started) * 1000)
            span.set("queue_wait_ms", round((model_started - queue_started) * 1000))
            span.set("inference_ms", round((finished - model_started) * 1000))
            content = _content_to_text(getattr(response, "content", response))
            usage = _extract_usage(response)
            response_metadata = getattr(response, "response_metadata", {}) or {}
            resolved_model = (
                response_metadata.get("model_name")
                if isinstance(response_metadata, dict)
                else None
            ) or model_name
            span.set("latency_ms", latency_ms)
            span.set("usage", usage)
            if extra_metadata:
                span.set("metadata", extra_metadata)
            return ModelCallResult(
                content=content,
                model=str(resolved_model),
                prompt_version=prompt_version,
                latency_ms=latency_ms,
                provider=provider,
                model_role=model_role,
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                total_tokens=usage["total_tokens"],
                metadata=response_metadata if isinstance(response_metadata, dict) else {},
            )


    async def ainvoke_structured(
        self,
        messages: list[BaseMessage],
        *,
        schema: type[BaseModel],
        prompt_version: str,
        operation: str,
        extra_metadata: dict[str, Any] | None = None,
    ) -> tuple[BaseModel, ModelCallResult]:
        """Invoke a LangChain structured-output model with a Pydantic schema.

        ``include_raw=True`` keeps the original AIMessage so the gateway can
        still record usage and model metadata. Domains must continue validating
        business invariants after schema parsing.
        """

        settings = self.settings or get_settings()
        if not bool(getattr(settings, "llm_structured_output", True)):
            raise ModelGatewayError(
                ModelErrorCategory.CONFIG,
                "结构化输出已关闭，回退到文本 JSON 模式。",
            )
        model_role = self._model_role_for_operation(operation)
        model = self._get_model(role=model_role)
        provider = str(getattr(settings, "llm_provider", "openai") or "openai").casefold()
        model_name = str(getattr(model, "model_name", "") or getattr(settings, "llm_model", "model"))
        prompt_hash = hashlib.sha256(
            "\n".join(str(message.content) for message in messages).encode("utf-8")
        ).hexdigest()
        with trace_span(
            "model.invoke_structured",
            kind="model",
            operation=operation,
            prompt_version=prompt_version,
            model=model_name,
            provider=provider,
            model_role=model_role,
            prompt_hash=prompt_hash,
            message_count=len(messages),
            output_schema=schema.__name__,
            concurrency_limit=int(getattr(settings, "llm_max_concurrency", 4)),
        ) as span:
            import time

            queue_started = time.perf_counter()
            model_started = queue_started
            try:
                structured_model = model.with_structured_output(schema, include_raw=True)
            except (AttributeError, NotImplementedError, ValueError) as exc:
                raise ModelGatewayError(
                    ModelErrorCategory.CONFIG,
                    "当前模型不支持 LangChain 结构化输出，请回退到 JSON 文本模式。",
                ) from exc
            try:
                async with self._get_semaphore():
                    model_started = time.perf_counter()
                    payload = await structured_model.ainvoke(messages)
            except Exception as exc:
                classified = _classify_model_error(exc)
                span.set("error_category", classified.category.value)
                span.set("retryable", classified.retryable)
                raise classified from exc

            if isinstance(payload, dict):
                raw = payload.get("raw")
                parsed = payload.get("parsed")
                parsing_error = payload.get("parsing_error")
            else:
                raw = payload
                parsed = payload
                parsing_error = None
            if parsing_error is not None or parsed is None:
                raise ModelGatewayError(
                    ModelErrorCategory.INVALID_OUTPUT,
                    "模型返回内容不符合约定的结构化 Schema。",
                )
            if not isinstance(parsed, schema):
                try:
                    parsed = schema.model_validate(parsed)
                except (TypeError, ValueError) as exc:
                    raise ModelGatewayError(
                        ModelErrorCategory.INVALID_OUTPUT,
                        "模型结构化输出无法通过 Pydantic 校验。",
                    ) from exc

            finished = time.perf_counter()
            latency_ms = round((finished - queue_started) * 1000)
            span.set("queue_wait_ms", round((model_started - queue_started) * 1000))
            span.set("inference_ms", round((finished - model_started) * 1000))
            usage = _extract_usage(raw)
            response_metadata = getattr(raw, "response_metadata", {}) or {}
            resolved_model = (
                response_metadata.get("model_name")
                if isinstance(response_metadata, dict)
                else None
            ) or model_name
            content = getattr(raw, "content", None)
            if not isinstance(content, str) or not content.strip():
                content = json.dumps(parsed.model_dump(mode="json"), ensure_ascii=False)
            span.set("latency_ms", latency_ms)
            span.set("usage", usage)
            if extra_metadata:
                span.set("metadata", extra_metadata)
            return parsed, ModelCallResult(
                content=content,
                model=str(resolved_model),
                prompt_version=prompt_version,
                latency_ms=latency_ms,
                provider=provider,
                model_role=model_role,
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                total_tokens=usage["total_tokens"],
                metadata=response_metadata if isinstance(response_metadata, dict) else {},
            )


@lru_cache(maxsize=1)
def get_model_gateway() -> LangChainModelGateway:
    """Return the process-wide gateway and reuse provider clients."""

    return LangChainModelGateway()


def strip_json_fence(content: str) -> str:
    """Strip an optional Markdown code fence without changing JSON itself."""

    import re

    return re.sub(
        r"^```(?:sql|json)?\s*|\s*```$",
        "",
        content.strip(),
        flags=re.IGNORECASE,
    ).strip()


def parse_json_object(content: str) -> dict[str, Any]:
    """Parse a model JSON object and raise a classified output error."""

    cleaned = strip_json_fence(content)
    try:
        parsed = json.loads(cleaned)
    except (TypeError, ValueError) as exc:
        raise ModelGatewayError(
            ModelErrorCategory.INVALID_OUTPUT,
            "模型没有返回有效的 JSON 对象。",
        ) from exc
    if not isinstance(parsed, dict):
        raise ModelGatewayError(
            ModelErrorCategory.INVALID_OUTPUT,
            "模型返回的 JSON 顶层必须是对象。",
        )
    return parsed
