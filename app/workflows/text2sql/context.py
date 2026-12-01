"""Build trusted model context and call the configured model gateway."""

import json

from pydantic import BaseModel

from app.harness.context import ContextBuilder
from app.harness.contracts import ContextKind, ContextSource, ModelErrorCategory, TrustLevel
from app.harness.model_gateway import ModelGatewayError, get_model_gateway
from app.harness.observability import trace_event

from .contracts import Text2SQLError


def _context_builder(settings) -> ContextBuilder:
    """Create the one context budget policy used by all planner-side calls."""

    return ContextBuilder(
        max_input_tokens=getattr(settings, "context_max_input_tokens", 12000),
        reserved_output_tokens=getattr(settings, "context_reserved_output_tokens", 2000),
    )

def _build_json_context(settings, *, system_prompt: str, source_name: str, payload: dict):
    """Wrap a structured JSON request as untrusted data for the model."""

    return _context_builder(settings).build(
        system_prompt=system_prompt,
        question="Return only the requested JSON object.",
        data_sources=[
            ContextSource(
                name=source_name,
                content=json.dumps(payload, ensure_ascii=False, default=str),
                trust=TrustLevel.UNTRUSTED,
                priority=100,
                required=True,
                kind=ContextKind.USER_INPUT,
            )
        ],
    )

async def _invoke_model_text(
    built_context,
    *,
    prompt_version: str,
    operation: str,
    failure_message: str,
    response_schema: type[BaseModel] | None = None,
) -> str:
    """Call the LangChain gateway and translate provider failures to domain errors."""

    trace_event(
        "context.assembled",
        kind="context",
        estimated_input_tokens=built_context.estimated_input_tokens,
        omitted_sources=built_context.omitted_sources,
        manifest=built_context.source_manifest,
    )
    gateway = get_model_gateway()
    if response_schema is not None:
        structured_invoke = getattr(gateway, "ainvoke_structured", None)
        if callable(structured_invoke):
            try:
                parsed, _result = await structured_invoke(
                    built_context.messages,
                    schema=response_schema,
                    prompt_version=prompt_version,
                    operation=operation,
                )
            except ModelGatewayError as exc:
                if exc.category is not ModelErrorCategory.CONFIG:
                    raise Text2SQLError(
                        f"{failure_message}（{exc.category.value}: {exc}）"
                    ) from exc
                # Provider does not support structured output; use the JSON
                # text path below rather than failing the user request.
                trace_event(
                    "model.structured_output_fallback",
                    kind="model",
                    operation=operation,
                    reason=str(exc),
                )
            else:
                return parsed.model_dump_json(exclude_none=True)
    try:
        result = await gateway.ainvoke_text(
            built_context.messages,
            prompt_version=prompt_version,
            operation=operation,
        )
    except ModelGatewayError as exc:
        raise Text2SQLError(f"{failure_message}（{exc.category.value}: {exc}）") from exc
    return result.content

def _schema_prompt(schema: list[dict]) -> str:
    """把数据库 Schema 渲染成提示词文本，让模型知道有哪些表和关联。"""

    # 把字典形式的 Schema 转成模型易读的表/字段/主键/外键说明。
    if not schema:
        return "No tables are available."
    lines = []
    # 逐表拼出字段清单，主键标为 PRIMARY KEY，帮助模型挑对字段和关联。
    for table in schema:
        columns = ", ".join(
            f"{column['name']} ({column['type']}"
            f"{' PRIMARY KEY' if column.get('primary_key') else ''})"
            for column in table["columns"]
        )
        lines.append(f"Table {table['name']}: {columns}")
        # 外键关系显式列出，模型据此写 JOIN，而不是猜测表间连接方式。
        for relation in table["relationships"]:
            lines.append(
                f"  Foreign key: {table['name']}.{','.join(relation['columns'])} -> "
                f"{relation['references_table']}.{','.join(relation['references_columns'])}"
            )
    return "\n".join(lines)
