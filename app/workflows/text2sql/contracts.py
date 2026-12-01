"""Typed contracts shared by Text2SQL workflow steps."""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from app.domain.schemas import BusinessQuerySpec


class Text2SQLError(Exception):
    pass

class PlannerQueryOutput(BaseModel):
    """Structured-output schema for one planned analysis."""

    question: str | None = None
    sql: str
    query_spec: dict[str, Any]

class PlannerOutput(BaseModel):
    """Structured-output envelope for execute / clarify / multi-query plans."""

    action: Literal["execute", "clarify"] | None = None
    sql: str | None = None
    query_spec: dict[str, Any] | None = None
    clarification_question: str | None = None
    queries: list[PlannerQueryOutput] | None = None

class FilterFieldOutput(BaseModel):
    """One output column exposed as a saved-view filter."""

    field: str
    label: str

class FilterFieldsOutput(BaseModel):
    """Structured-output schema for saved-view filter field mapping."""

    filters: list[FilterFieldOutput] = []
    unmatched: list[str] = []

class FilterValueOutput(BaseModel):
    """One concrete filter value extracted from a natural-language request."""

    field: str
    operator: str
    value: str | int | float | bool | list[str | int | float | bool] | None = None

class FilterDateRangeOutput(BaseModel):
    """One date range extracted from a natural-language request."""

    field: str
    start: str | None = None
    end: str | None = None

class FilterValuesOutput(BaseModel):
    """Structured-output schema for current saved-view filtering."""

    filters: list[FilterValueOutput] = []
    date_ranges: list[FilterDateRangeOutput] = []
    search: str | None = None
    clarification: str | None = None

@dataclass
class PlannedQuery:
    """复合问题拆分出的单个分析项：一项分析对应一个问题和一条 SQL。"""

    # dataclass 自动生成构造方法；每个分析项保存问题、SQL 和结构化查询要求。
    question: str
    sql: str
    query_spec: BusinessQuerySpec

@dataclass
class QueryPlan:
    """模型给出的完整查询计划：要么执行一组查询，要么向用户追问澄清。"""

    # action 为 execute（查询）或 clarify（追问）；queries 保存复合问题的分析项。
    action: str
    sql: str | None = None
    clarification_question: str | None = None
    query_spec: BusinessQuerySpec | None = None
    queries: list[PlannedQuery] | None = None
