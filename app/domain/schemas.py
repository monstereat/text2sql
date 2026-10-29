import json
import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class QueryRequest(BaseModel):
    """请求模型：一次 Text2SQL 查询请求，承载自然语言问题、可选行数上限和会话 ID。"""

    question: str = Field(min_length=1, max_length=2000)
    max_rows: int | None = Field(default=None, ge=1, le=1000)
    session_id: str | None = Field(default=None, min_length=1, max_length=64)


class InsightEvidence(BaseModel):
    """响应内部模型：经营建议中引用的一条证据（字段名、真实结果值和解释说明）。"""

    field: str
    value: Any
    explanation: str
    analysis: str | None = None


class BusinessRecommendation(BaseModel):
    """响应内部模型：一条结构化经营建议（标题、证据、行动、跟踪指标和风险提示）。"""

    title: str
    evidence: list[InsightEvidence] = Field(min_length=1)
    action: str
    metric_to_track: str
    caveat: str


class BusinessInsights(BaseModel):
    """响应内部模型：基于查询结果生成的经营分析；status 标记建议是否可用及原因。"""

    status: Literal["available", "insufficient_data", "unavailable"]
    summary: str
    recommendations: list[BusinessRecommendation] = Field(default_factory=list)
    data_gaps: list[str] = Field(default_factory=list)


class QueryFilter(BaseModel):
    """嵌套模型：单个筛选条件（字段、操作符、值）；操作符支持多种别名写法。"""

    field: str
    operator: Literal["=", "!=", ">", ">=", "<", "<=", "in", "not_in", "like"]
    value: Any

    @field_validator("operator", mode="before")
    @classmethod
    def normalize_operator(cls, value: Any) -> Any:
        aliases = {"==": "=", "eq": "=", "equals": "=", "ne": "!=", "<>": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<=", "not in": "not_in"}
        return aliases.get(value.casefold(), value.casefold()) if isinstance(value, str) else value


class QuerySort(BaseModel):
    """嵌套模型：单个排序条件，即按哪个字段、升序还是降序。"""

    field: str
    direction: Literal["asc", "desc"] = "asc"

    @field_validator("direction", mode="before")
    @classmethod
    def normalize_direction(cls, value: Any) -> Any:
        return value.casefold() if isinstance(value, str) else value


class QueryTimeRange(BaseModel):
    """嵌套模型：时间范围筛选；自动兼容 start_date/end_date/inclusive 等旧字段名。"""

    field: str | None = None
    start: str | None = None
    end: str | None = None
    end_inclusive: bool = False  # 结束日期是否按整日包含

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
    """记录用户想统计什么、按什么分组、时间范围和筛选排序，供后端与 SQL 对照检查。"""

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
                match = re.fullmatch(r"(.+?)\s+(not\s+in|in|>=|<=|!=|<>|==|=|>|<|like)\s+(.+)", item.strip(), re.IGNORECASE)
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
    """响应内部模型：一项 SQL 语义校验的结果（校验名称、是否通过、详细说明）。"""

    name: str
    passed: bool
    detail: str


class QueryEvidence(BaseModel):
    """响应内部模型：查询证据链，串联业务意图、语义校验、指标口径、SQL 与结果摘要。"""

    query_spec: BusinessQuerySpec
    semantic_checks: list[SemanticCheck] = Field(default_factory=list)
    # 指标口径说明，解释每个指标如何计算。
    metric_definitions: list[dict[str, str]] = Field(default_factory=list)
    sql: str
    result_summary: str
    result_count: int
    truncated: bool = False
    recommendation_evidence: list[InsightEvidence] = Field(default_factory=list)


class QueryResultSet(BaseModel):
    """响应内部模型：复合查询拆分出的单个分析项的完整结果（状态、SQL、列、行等）。"""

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
    """响应模型：查询接口的最终返回；单查询填主体字段，复合查询逐项填 result_sets。"""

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
    """嵌套模型：保存视图 DSL 中的一个可筛字段（字段名、中文标签、类型、可用操作符）。"""

    field: str
    label: str
    kind: Literal["text", "number", "date"]
    operators: list[Literal["contains", "equals", "gte", "lte", "between"]]


class SavedViewFilterDSL(BaseModel):
    """嵌套模型：保存视图固化的筛选 DSL（版本号、源表筛选、输出列筛选和排序字段）。"""

    version: Literal[1] = 1
    filters: list[SavedViewFilterField] = Field(default_factory=list, max_length=12)
    # 源表筛选作用于聚合前，filters 作用于聚合后的输出列。
    source_filters: list[SavedViewFilterField] = Field(default_factory=list, max_length=12)
    sort_fields: list[str] = Field(default_factory=list)


class SavedViewPageNode(BaseModel):
    """页面 DSL 的组件节点；组件名只能来自前端固定注册表。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    component_name: Literal[
        "Page", "Header", "FilterPanel", "Table", "Pagination", "InsightsPanel", "ExportButton"
    ] = Field(alias="componentName")
    props: dict[str, Any] = Field(default_factory=dict, max_length=20)
    children: list["SavedViewPageNode"] = Field(default_factory=list, max_length=20)


class SavedViewPageDataSources(BaseModel):
    """页面可读取的数据来源；只开放视图、查询结果、筛选 DSL 和页面状态。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    view: Literal["saved_view"] = "saved_view"
    result: Literal["saved_view_result"] = "saved_view_result"
    filter_dsl: Literal["saved_view_filter_dsl"] = Field(
        default="saved_view_filter_dsl", alias="filterDsl"
    )
    state: Literal["saved_view_page_state"] = "saved_view_page_state"


class SavedViewPageState(BaseModel):
    """页面运行状态的初始值；实际筛选值由用户在页面运行时修改。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    search: str = ""
    filters: dict[str, Any] = Field(default_factory=dict, max_length=12)
    sort_by: str = Field(default="", alias="sortBy")
    sort_direction: Literal["asc", "desc"] = Field(default="asc", alias="sortDirection")
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=20, ge=1, le=100, alias="pageSize")


class SavedViewPageAction(BaseModel):
    """页面动作只能调用已登记的视图查询或导出能力。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    type: Literal["run_saved_view", "export_saved_view"]
    reset_page: bool = Field(default=False, alias="resetPage")
    include_insights: Literal["auto", "never"] = Field(default="auto", alias="includeInsights")


class SavedViewPageDSL(BaseModel):
    """整页描述：组件树、数据源、页面状态、动作以及原有筛选 DSL。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    version: Literal[2] = 2
    page: SavedViewPageNode
    data_sources: SavedViewPageDataSources = Field(alias="dataSources")
    state: SavedViewPageState = Field(default_factory=SavedViewPageState)
    actions: dict[str, SavedViewPageAction] = Field(max_length=3)
    filter_dsl: SavedViewFilterDSL = Field(alias="filterDsl")


class SavedViewCreate(BaseModel):
    """请求模型：把已通过语义校验的查询保存为常用视图（配置写入 data/saved_views.json）。"""

    name: str = Field(min_length=1, max_length=40)
    question: str = Field(min_length=1, max_length=2000)
    sql: str = Field(min_length=1, max_length=10000)
    query_spec: BusinessQuerySpec
    filter_description: str | None = Field(default=None, max_length=1000)
    filter_dsl: SavedViewFilterDSL | None = None
    page_dsl: SavedViewPageDSL | None = None
    insights_requested: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class SavedViewFilterPreviewRequest(BaseModel):
    """请求模型：把自然语言筛选描述解析成 DSL 预览，仅供用户确认，不会直接保存。"""

    question: str = Field(min_length=1, max_length=2000)
    sql: str = Field(min_length=1, max_length=10000)
    query_spec: BusinessQuerySpec
    filter_description: str = Field(min_length=1, max_length=1000)


class SavedViewAskRequest(BaseModel):
    """请求模型：对选中的保存视图提问，只做筛选/排序/分页，不重新生成 SQL。"""

    question: str = Field(min_length=1, max_length=2000)
    sort_by: str | None = Field(default=None, max_length=128)
    sort_direction: Literal["asc", "desc"] = "asc"
    page_size: int = Field(default=20, ge=1, le=100)

class SavedViewFilter(BaseModel):
    """嵌套模型：保存视图运行时的单个筛选条件（字段、操作符和字符串值）。"""

    field: str = Field(min_length=1, max_length=128)
    operator: Literal["equals", "contains", "gte", "lte"]
    value: str = Field(max_length=500)


class SavedViewDateRange(BaseModel):
    """嵌套模型：保存视图运行时的日期范围筛选，至少填一个日期且结束不早于开始。"""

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
    """请求模型：运行已保存视图，可控制是否生成当前筛选结果的经营建议。"""

    search: str | None = Field(default=None, max_length=200)
    filters: list[SavedViewFilter] = Field(default_factory=list, max_length=12)
    date_range: SavedViewDateRange | None = None
    # 多组日期范围，可分别作用于不同的日期字段。
    date_ranges: list[SavedViewDateRange] = Field(default_factory=list, max_length=12)
    sort_by: str | None = Field(default=None, max_length=128)
    sort_direction: Literal["asc", "desc"] = "asc"
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=20, ge=1, le=100)
    include_insights: bool | None = None


class SavedViewSummary(BaseModel):
    """响应模型：已保存视图列表中的单个摘要项，不含筛选 DSL 和查询数据。"""

    id: str
    name: str
    question: str
    columns: list[str]
    created_at: str
    insights_requested: bool = False
    page_dsl: SavedViewPageDSL | None = None


class SavedViewRunResponse(BaseModel):
    """响应模型：运行已保存视图的返回，包含数据、筛选 DSL 和可选经营建议。"""

    id: str
    name: str
    question: str
    columns: list[str]
    date_columns: list[str] = Field(default_factory=list)
    filter_dsl: SavedViewFilterDSL = Field(default_factory=SavedViewFilterDSL)
    page_dsl: SavedViewPageDSL | None = None
    insights: BusinessInsights | None = None
    rows: list[dict]
    total: int
    page: int
    page_size: int
    truncated: bool = False
    duration_ms: int = 0


class ExcelExportSheet(BaseModel):
    """请求内部模型：一个待导出的工作表（表名、列、中文表头映射和已返回的行）。"""

    name: str = Field(min_length=1, max_length=100)
    columns: list[str] = Field(min_length=1, max_length=200)
    column_labels: dict[str, str] = Field(default_factory=dict)
    rows: list[dict[str, Any]] = Field(max_length=1000)


class ExcelExportRequest(BaseModel):
    """请求模型：Excel 导出请求；sheets 与复合查询的成功分析项一一对应（最多 4 个）。"""

    sheets: list[ExcelExportSheet] = Field(min_length=1, max_length=4)
