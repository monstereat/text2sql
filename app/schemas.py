import json
import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    max_rows: int | None = Field(default=None, ge=1, le=1000)
    session_id: str | None = Field(default=None, min_length=1, max_length=64)


class InsightEvidence(BaseModel):
    field: str
    value: Any
    explanation: str
    analysis: str | None = None


class BusinessRecommendation(BaseModel):
    title: str
    evidence: list[InsightEvidence] = Field(min_length=1)
    action: str
    metric_to_track: str
    caveat: str


class BusinessInsights(BaseModel):
    status: Literal["available", "insufficient_data", "unavailable"]
    summary: str
    recommendations: list[BusinessRecommendation] = Field(default_factory=list)
    data_gaps: list[str] = Field(default_factory=list)


class QueryFilter(BaseModel):
    field: str
    operator: Literal["=", "!=", ">", ">=", "<", "<=", "in", "not_in", "like"]
    value: Any

    @field_validator("operator", mode="before")
    @classmethod
    def normalize_operator(cls, value: Any) -> Any:
        aliases = {"==": "=", "eq": "=", "equals": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<=", "not in": "not_in"}
        return aliases.get(value.casefold(), value.casefold()) if isinstance(value, str) else value


class QuerySort(BaseModel):
    field: str
    direction: Literal["asc", "desc"] = "asc"

    @field_validator("direction", mode="before")
    @classmethod
    def normalize_direction(cls, value: Any) -> Any:
        return value.casefold() if isinstance(value, str) else value


class QueryTimeRange(BaseModel):
    field: str | None = None
    start: str | None = None
    end: str | None = None
    end_inclusive: bool = False

    @model_validator(mode="before")
    @classmethod
    def normalize_bounds(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        normalized.setdefault("start", normalized.get("start_date"))
        normalized.setdefault("end", normalized.get("end_date"))
        normalized.setdefault("end_inclusive", normalized.get("inclusive", False))
        return normalized


class BusinessQuerySpec(BaseModel):
    metrics: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    time_range: QueryTimeRange | None = None
    filters: list[QueryFilter] = Field(default_factory=list)
    order_by: list[QuerySort] = Field(default_factory=list)
    limit: int | None = Field(default=None, ge=1)

    @field_validator("filters", mode="before")
    @classmethod
    def normalize_filters(cls, values: Any) -> Any:
        if not isinstance(values, list):
            return values
        normalized = []
        for item in values:
            if isinstance(item, str):
                match = re.fullmatch(r"(.+?)\s+(not\s+in|in|>=|<=|!=|==|=|>|<|like)\s+(.+)", item.strip(), re.IGNORECASE)
                if not match:
                    normalized.append(item)
                    continue
                field, operator, raw_value = match.groups()
                raw_value = raw_value.strip()
                if operator.casefold() in {"in", "not in"}:
                    members = raw_value.strip("()[]").split(",")
                    value = [_parse_filter_value(member) for member in members if member.strip()]
                else:
                    value = _parse_filter_value(raw_value)
                normalized.append({"field": field.strip(), "operator": operator.casefold(), "value": value})
            elif isinstance(item, dict):
                normalized.append({**item, "operator": item.get("operator", item.get("op"))})
            else:
                normalized.append(item)
        return normalized

    @field_validator("order_by", mode="before")
    @classmethod
    def normalize_sort(cls, values: Any) -> Any:
        if not isinstance(values, list):
            return values
        normalized = []
        for item in values:
            if isinstance(item, str):
                match = re.fullmatch(r"(.+?)(?:\s+(asc|desc))?", item.strip(), re.IGNORECASE)
                normalized.append({"field": match.group(1).strip(), "direction": (match.group(2) or "asc").lower()})
            elif isinstance(item, dict):
                normalized.append({**item, "direction": item.get("direction", item.get("order", "asc"))})
            else:
                normalized.append(item)
        return normalized


def _parse_filter_value(value: str) -> Any:
    token = value.strip()
    try:
        return json.loads(token)
    except json.JSONDecodeError:
        if len(token) >= 2 and token[0] == token[-1] and token[0] in {"'", '"'}:
            return token[1:-1]
        return token


class SemanticCheck(BaseModel):
    name: str
    passed: bool
    detail: str


class QueryEvidence(BaseModel):
    query_spec: BusinessQuerySpec
    semantic_checks: list[SemanticCheck] = Field(default_factory=list)
    metric_definitions: list[dict[str, str]] = Field(default_factory=list)
    sql: str
    result_summary: str
    result_count: int
    truncated: bool = False
    recommendation_evidence: list[InsightEvidence] = Field(default_factory=list)


class QueryResultSet(BaseModel):
    question: str
    status: Literal["completed", "failed"] = "completed"
    sql: str | None = None
    mode: str | None = None
    template_name: str | None = None
    summary: str | None = None
    chart: dict | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    duration_ms: int = 0
    evidence: QueryEvidence | None = None
    error: str | None = None


class QueryResponse(BaseModel):
    question: str
    session_id: str
    status: str
    sql: str | None = None
    mode: str | None = None
    template_name: str | None = None
    clarification_question: str | None = None
    summary: str | None = None
    chart: dict | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    duration_ms: int = 0
    insights: BusinessInsights | None = None
    evidence: QueryEvidence | None = None
    result_sets: list[QueryResultSet] = Field(default_factory=list)


class SavedViewFilterField(BaseModel):
    field: str
    label: str
    kind: Literal["text", "number", "date"]
    operators: list[Literal["contains", "equals", "gte", "lte", "between"]]


class SavedViewFilterDSL(BaseModel):
    version: Literal[1] = 1
    filters: list[SavedViewFilterField] = Field(default_factory=list, max_length=12)
    source_filters: list[SavedViewFilterField] = Field(default_factory=list, max_length=12)
    sort_fields: list[str] = Field(default_factory=list)


class SavedViewCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    question: str = Field(min_length=1, max_length=2000)
    sql: str = Field(min_length=1, max_length=10000)
    query_spec: BusinessQuerySpec
    filter_description: str | None = Field(default=None, max_length=1000)
    filter_dsl: SavedViewFilterDSL | None = None

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class SavedViewFilterPreviewRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    sql: str = Field(min_length=1, max_length=10000)
    query_spec: BusinessQuerySpec
    filter_description: str = Field(min_length=1, max_length=1000)


class SavedViewAskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    sort_by: str | None = Field(default=None, max_length=128)
    sort_direction: Literal["asc", "desc"] = "asc"
    page_size: int = Field(default=20, ge=1, le=100)

class SavedViewFilter(BaseModel):
    field: str = Field(min_length=1, max_length=128)
    operator: Literal["equals", "contains", "gte", "lte"]
    value: str = Field(max_length=500)


class SavedViewDateRange(BaseModel):
    field: str = Field(min_length=1, max_length=128)
    start: date | None = None
    end: date | None = None

    @model_validator(mode="after")
    def validate_bounds(self):
        if self.start is None and self.end is None:
            raise ValueError("时间范围至少需要填写一个日期。")
        if self.start and self.end and self.end < self.start:
            raise ValueError("结束日期不能早于开始日期。")
        return self


class SavedViewRunRequest(BaseModel):
    search: str | None = Field(default=None, max_length=200)
    filters: list[SavedViewFilter] = Field(default_factory=list, max_length=12)
    date_range: SavedViewDateRange | None = None
    date_ranges: list[SavedViewDateRange] = Field(default_factory=list, max_length=12)
    sort_by: str | None = Field(default=None, max_length=128)
    sort_direction: Literal["asc", "desc"] = "asc"
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=20, ge=1, le=100)


class SavedViewSummary(BaseModel):
    id: str
    name: str
    question: str
    columns: list[str]
    created_at: str


class SavedViewRunResponse(BaseModel):
    id: str
    name: str
    question: str
    columns: list[str]
    date_columns: list[str] = Field(default_factory=list)
    filter_dsl: SavedViewFilterDSL = Field(default_factory=SavedViewFilterDSL)
    rows: list[dict]
    total: int
    page: int
    page_size: int
    truncated: bool = False
    duration_ms: int = 0


class ExcelExportSheet(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    columns: list[str] = Field(min_length=1, max_length=200)
    column_labels: dict[str, str] = Field(default_factory=dict)
    rows: list[dict[str, Any]] = Field(max_length=1000)


class ExcelExportRequest(BaseModel):
    sheets: list[ExcelExportSheet] = Field(min_length=1, max_length=4)
