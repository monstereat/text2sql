"""Application tools used by the deterministic Text2SQL harness."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from pydantic import BaseModel, Field

from app.domain.sql_guard import validate_select
from app.harness.contracts import ToolRisk
from app.harness.tool_runtime import (
    ToolContext,
    ToolInputError,
    ToolRuntime,
    ToolSpec,
)
from app.infrastructure.query_executor import execute_readonly


class ReadOnlySqlInput(BaseModel):
    """Model/proposal-independent input for the only production DB tool."""

    sql: str = Field(min_length=1)
    max_rows: int = Field(ge=1, le=1000)
    timeout_seconds: int = Field(ge=1, le=120)
    parameters: dict[str, Any] = Field(default_factory=dict)


class ReadOnlySqlOutput(BaseModel):
    """Safe SQL plus normalized query data returned to the orchestration layer."""

    safe_sql: str
    columns: list[str]
    rows: list[dict[str, Any]]
    truncated: bool


def _execute_readonly_sql(
    input_data: ReadOnlySqlInput,
    context: ToolContext,
) -> ReadOnlySqlOutput:
    if context.engine is None:
        raise ToolInputError("只读 SQL 工具缺少可信数据库连接。")
    dialect = context.engine.dialect.name
    # The tool repeats the AST gate even when the caller already validated SQL.
    # This is the non-bypassable execution boundary: raw SQL never reaches the
    # driver from a model response without this check.
    safe_sql = validate_select(input_data.sql, dialect, input_data.max_rows)
    columns, rows, truncated = execute_readonly(
        context.engine,
        safe_sql,
        input_data.max_rows,
        input_data.timeout_seconds,
        input_data.parameters or None,
    )
    return ReadOnlySqlOutput(
        safe_sql=safe_sql,
        columns=columns,
        rows=rows,
        truncated=truncated,
    )


@lru_cache(maxsize=1)
def get_tool_runtime() -> ToolRuntime:
    """Build the immutable-in-practice tool allowlist once per process."""

    runtime = ToolRuntime()
    runtime.register(
        ToolSpec(
            name="execute_readonly_sql",
            description=(
                "Validate an AST against the read-only SELECT policy, enforce a row limit, "
                "and execute it on the trusted primary database connection."
            ),
            input_model=ReadOnlySqlInput,
            risk=ToolRisk.READ_ONLY,
            timeout_seconds=120,
            version="1.0.0",
            category="database",
            concurrency_safe=True,
            requires_approval=False,
        ),
        _execute_readonly_sql,
    )
    return runtime
