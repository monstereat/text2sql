import re

import sqlglot
from fastapi import APIRouter, HTTPException

from app.api.routes.filter_values import parse_decimal_filter
from app.domain.schemas import (
    SavedViewDateRange,
    SavedViewFilter,
    SavedViewFilterDSL,
    SavedViewFilterField,
)
from app.workflows.text2sql import (
    generate_saved_view_filter_fields,
)

router = APIRouter()


async def compile_filter_dsl(description, question, columns, kinds):
    """调用模型把自然语言筛选描述解析成 DSL；可筛字段只能来自查询输出列。"""
    # 只把真实输出列和列类型传给模型，从源头限制模型可引用的字段
    parsed = await generate_saved_view_filter_fields(description, question, columns, kinds)
    unmatched = parsed.get("unmatched", [])
    raw_filters = parsed.get("filters", [])
    # 模型输出不可全信：先做基本结构检查，防住格式异常
    if not isinstance(unmatched, list) or not isinstance(raw_filters, list):
        raise HTTPException(status_code=422, detail="筛选配置解析结果格式无效，请调整描述后重试。")
    if unmatched:
        names = "、".join(str(name) for name in unmatched[:8])
        raise HTTPException(
            status_code=422,
            detail=f"这些筛选字段未包含在查询结果中：{names}。请先让查询结果返回对应字段。",
        )
    filter_fields = []
    seen_fields = set()
    for item in raw_filters:
        if not isinstance(item, dict):
            raise HTTPException(status_code=422, detail="筛选配置解析结果格式无效，请调整描述后重试。")
        field = item.get("field")
        # 二次防线：即使模型漏报 unmatched，也要确保字段确实存在于输出列
        if field not in columns:
            raise HTTPException(
                status_code=422,
                detail=f"筛选字段不在查询结果中：{field}。可筛字段只能来自查询输出列。",
            )
        # 同一字段重复出现时只保留第一次
        if field in seen_fields:
            continue
        seen_fields.add(field)
        # 字段类型决定可用操作符（日期只支持范围，数字可比较，文本可包含/相等）
        kind = kinds.get(field, "text")
        operators = filter_operators(kind)
        label = item.get("label")
        # 中文标签最长 40 字符，缺省时直接用字段名
        filter_fields.append({
            "field": field,
            "label": label.strip()[:40] if isinstance(label, str) and label.strip() else field,
            "kind": kind,
            "operators": operators,
        })
    if not filter_fields:
        raise HTTPException(status_code=422, detail="没有从描述中识别出可筛选字段，请换一种说法。")
    # 限制筛选字段数量，避免单个标签配置过重
    if len(filter_fields) > 12:
        raise HTTPException(status_code=422, detail="一个标签最多配置 12 个筛选字段。")
    # 排序字段默认放开为全部输出列（真正排序时还会再校验）
    return SavedViewFilterDSL(filters=filter_fields, sort_fields=columns)


def compile_saved_view_filter_values(parsed, filter_dsl):
    """校验模型解析出的筛选值并转成类型安全对象；只放行 DSL 允许的字段和操作符。

    返回 (输出列筛选, 日期范围筛选, 全文检索词) 三元组；识别不到有效条件时抛错。
    """
    raw_filters = parsed.get("filters", [])
    raw_date_ranges = parsed.get("date_ranges", [])
    raw_search = parsed.get("search")
    clarification = parsed.get("clarification")
    # 先做结构检查：模型输出不符合预期格式时直接报错
    if not isinstance(raw_filters, list) or not isinstance(raw_date_ranges, list):
        raise TypeError("自然语言筛选解析结果格式无效，请调整说法后重试。")

    # 建“字段名 → DSL 定义”的索引，逐条核对模型给出的筛选是否被允许
    definitions = {
        item.field: item
        for item in (*filter_dsl.filters, *filter_dsl.source_filters)
    }
    filters = []
    for item in raw_filters:
        if not isinstance(item, dict):
            raise TypeError("自然语言筛选解析结果格式无效，请调整说法后重试。")
        field = item.get("field")
        operator = item.get("operator")
        definition = definitions.get(field)
        # 字段不在 DSL 里 → 拒绝，防止模型越权筛选未配置的列
        if not definition:
            raise ValueError(f"字段不属于当前表格可筛范围：{field}")
        # 日期字段只允许 between（走独立的日期范围处理）；操作符必须在允许列表内
        if definition.kind == "date" or operator not in definition.operators:
            raise ValueError(f"当前表格不支持该筛选条件：{definition.label}")
        # 筛选值必须是字符串/数字且不是布尔值
        value = item.get("value")
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise TypeError(f"筛选值无效：{definition.label}")
        value = str(value).strip()
        if not value or len(value) > 500:
            raise ValueError(f"筛选值无效：{definition.label}")
        # 数字字段统一转成标准数字字符串，避免 "1.0" 与 "1" 被当成不同值
        if definition.kind == "number":
            value = str(parse_decimal_filter(value))
        filters.append(SavedViewFilter(field=field, operator=operator, value=value))

    date_ranges = []
    for item in raw_date_ranges:
        if not isinstance(item, dict):
            raise TypeError("自然语言日期筛选解析结果格式无效。")
        field = item.get("field")
        definition = definitions.get(field)
        # 日期范围只允许配置为支持 between 的日期字段
        if not definition or definition.kind != "date" or "between" not in definition.operators:
            raise ValueError(f"日期字段不属于当前表格可筛范围：{field}")
        date_ranges.append(SavedViewDateRange(
            field=field,
            start=item.get("start"),
            end=item.get("end"),
        ))

    # 全文检索词：可选，最长 200 字符
    if raw_search is not None and not isinstance(raw_search, str):
        raise ValueError("全文检索词格式无效。")
    search = raw_search.strip() if isinstance(raw_search, str) else None
    if search and len(search) > 200:
        raise ValueError("全文检索词不能超过 200 个字符。")
    # 一个有效条件都没有：优先展示模型的澄清追问，否则给通用提示
    if not filters and not date_ranges and not search:
        message = clarification.strip() if isinstance(clarification, str) else ""
        raise ValueError(message or "没有识别到当前表格支持的筛选条件，请明确字段和值。")
    # 条件数量上限与 compile_filter_dsl 保持一致
    if len(filters) > 12 or len(date_ranges) > 12:
        raise ValueError("一次自然语言筛选最多支持 12 个筛选条件。")
    return filters, date_ranges, search or None


def filter_operators(kind):
    """返回某字段类型允许的筛选操作符：日期区间、数字比较、文本包含/相等。"""
    return {
        "date": ["between"],
        "number": ["equals", "gte", "lte"],
        "text": ["contains", "equals"],
    }[kind]


def default_filter_dsl(columns, kinds):
    """没有自然语言筛选描述时生成默认 DSL：前 12 个输出列全部可筛、可排序。"""
    return SavedViewFilterDSL(
        filters=[
            # 标签暂用字段名本身，操作符按推断出的字段类型给出
            {"field": field, "label": field, "kind": kinds.get(field, "text"), "operators": filter_operators(kinds.get(field, "text"))}
            for field in columns[:12]
        ],
        sort_fields=columns,
    )


def validate_confirmed_filter_dsl(filter_dsl, columns, kinds, sql, dialect, schema):
    """回验前端确认后的筛选 DSL：字段、类型、操作符必须与服务端推断完全一致。"""
    # 先用 Pydantic 模型校验整体结构（字段名、类型枚举等）
    filter_dsl = SavedViewFilterDSL.model_validate(filter_dsl)
    if not filter_dsl.filters:
        raise HTTPException(status_code=422, detail="筛选 DSL 至少需要配置一个筛选字段。")
    seen_fields = set()
    for item in filter_dsl.filters:
        # 每个筛选字段必须是真实输出列且不重复
        if item.field not in columns:
            raise HTTPException(status_code=422, detail=f"筛选字段不在查询结果中：{item.field}。")
        if item.field in seen_fields:
            raise HTTPException(status_code=422, detail=f"筛选 DSL 字段重复：{item.field}。")
        seen_fields.add(item.field)
        # 类型与操作符必须与按真实数据推断的结果一致，防止前端篡改
        kind = kinds.get(item.field, "text")
        if item.kind != kind or set(item.operators) != set(filter_operators(kind)):
            raise HTTPException(status_code=422, detail=f"筛选 DSL 字段类型或操作符无效：{item.field}。")
    if not set(filter_dsl.sort_fields).issubset(columns):
        raise HTTPException(status_code=422, detail="DSL 排序字段不在查询结果中。")
    # 源表日期字段不写死在标签里：运行时由真实 Schema 和查询源表自动发现，
    # 见 discover_source_date_filters，避免 Schema 变化后标签失效
    if filter_dsl.source_filters:
        raise HTTPException(status_code=422, detail="源表日期筛选字段由数据库 Schema 和查询源表自动发现，无需写入标签 DSL。")
    return filter_dsl


def saved_view_filter_dsl(view, dialect, schema):
    """读取视图的筛选 DSL 并校验；旧数据没有 DSL 时按输出列生成兼容版本。

    最后自动发现源表日期字段（source_filters），供“聚合前的日期筛选”使用。
    """
    page_dsl = view.get("page_dsl")
    raw_dsl = (
        page_dsl.get("filterDsl") or page_dsl.get("filter_dsl")
        if isinstance(page_dsl, dict)
        else None
    ) or view.get("filter_dsl")
    if not raw_dsl:
        # 兼容旧数据：按输出列逐个生成可筛字段（最多 12 个），等价于默认 DSL
        raw_filters = []
        for field in view["columns"][:12]:
            kind = view.get("column_kinds", {}).get(field, "text")
            operators = filter_operators(kind)
            raw_filters.append({"field": field, "label": field, "kind": kind, "operators": operators})
        raw_dsl = {
            "version": 1,
            "filters": raw_filters,
            "source_filters": [],
            "sort_fields": view["columns"],
        }
    # 用 Pydantic 模型还原 DSL 的结构化表示
    filter_dsl = SavedViewFilterDSL.model_validate(raw_dsl)
    kinds = view.get("column_kinds", {})
    # DSL 内容必须与服务端推断一致：字段在输出列内、类型匹配、操作符合法
    for item in filter_dsl.filters:
        if item.field not in view["columns"]:
            raise ValueError(f"DSL 筛选字段不在查询结果中：{item.field}")
        if item.kind != kinds.get(item.field, "text"):
            raise ValueError(f"DSL 字段类型与查询结果不一致：{item.field}")
        allowed_operators = {
            "text": {"contains", "equals"},
            "number": {"equals", "gte", "lte"},
            "date": {"between"},
        }[item.kind]
        if not item.operators or not set(item.operators).issubset(allowed_operators):
            raise ValueError(f"DSL 筛选操作符无效：{item.field}")
    if not set(filter_dsl.sort_fields).issubset(view["columns"]):
        raise ValueError("DSL 排序字段不在查询结果中。")
    # 从真实 Schema + 查询 SQL 引用的源表自动发现日期字段（不写死在标签里）
    source_filters = discover_source_date_filters(
        view["sql"], dialect, schema
    )
    # 输出列里已有的日期字段不再作为源表字段，避免同一日期被双重筛选
    output_fields = {item.field.casefold() for item in filter_dsl.filters}
    source_filters = [
        item for item in source_filters
        if item.field.rsplit(".", 1)[-1].casefold() not in output_fields
    ]
    return filter_dsl.model_copy(update={"source_filters": source_filters})


def discover_source_date_filters(sql, dialect, schema):
    """Build source date filters from tables used by the saved query and live schema."""
    # 把 SQL 解析成 AST，提取查询实际引用的表名（与查询无关的表不进入筛选范围）
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.ParseError as exc:
        raise ValueError("查询 SQL 无法解析，不能发现源表日期字段。") from exc

    referenced_tables = {
        table.name.casefold()
        for table in query.find_all(sqlglot.exp.Table)
        if table.name
    }
    fields = []
    for table in schema:
        # 只遍历查询真正用到的表
        if not isinstance(table, dict) or table.get("name", "").casefold() not in referenced_tables:
            continue
        table_name = table["name"]
        for column in table.get("columns", []):
            if not isinstance(column, dict) or not column.get("name"):
                continue
            column_name = column["name"]
            # 字段名写成 table.column，跨表重名列也能唯一定位
            field = f"{table_name}.{column_name}"
            # 按真实列类型和列名判断日期字段，不维护第二份字段清单。
            if not is_source_date_column(column):
                continue
            fields.append(SavedViewFilterField(
                field=field,
                label=field,
                kind="date",
                operators=["between"],
            ))

    # 收尾再整体校验一遍：字段存在、类型正确且在 SQL 中唯一出现
    validate_source_filter_fields(fields, sql, dialect, schema)
    return fields


def is_source_date_column(column):
    """判断真实 Schema 中的列是否为日期/时间字段：只看列类型和列名。"""
    # 数据库类型名含 date/time/timestamp 直接认定
    column_type = str(column.get("type", "")).casefold()
    if any(token in column_type for token in ("date", "time", "timestamp")):
        return True

    # 类型看不出时按列名猜：created_at、order_date 这类命名视为时间字段
    name = str(column.get("name", "")).casefold()
    normalized = re.sub(r"[^a-z0-9]+", "_", name).strip("_")
    has_time_suffix = normalized in {"date", "time", "datetime", "timestamp"} or normalized.endswith(
        ("_date", "_time", "_datetime", "_timestamp", "_at")
    )
    return has_time_suffix


def validate_source_filter_fields(source_filters, sql, dialect, schema):
    """逐条校验自动发现的源表日期字段：真实存在、类型正确、且在 SQL 中唯一出现。"""
    if not source_filters:
        return
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.ParseError as exc:
        raise ValueError("查询 SQL 无法解析，不能配置源表筛选字段。") from exc
    tables = [item for item in schema if isinstance(item, dict)]
    referenced_tables = list(query.find_all(sqlglot.exp.Table))
    seen_fields = set()
    for item in source_filters:
        if item.field in seen_fields:
            raise ValueError(f"源表筛选字段重复：{item.field}")
        seen_fields.add(item.field)
        # 字段必须是 table.column 形式
        parts = item.field.split(".")
        if len(parts) != 2:
            raise ValueError(f"源表筛选字段必须使用 table.column 格式：{item.field}")
        table_name, column_name = parts
        # 字段必须真实存在于当前 Schema
        table = next((entry for entry in tables if entry.get("name", "").casefold() == table_name.casefold()), None)
        column = next((
            entry for entry in (table or {}).get("columns", [])
            if entry.get("name", "").casefold() == column_name.casefold()
        ), None)
        if not table or not column:
            raise ValueError(f"源表字段不存在于当前 Schema：{item.field}")
        # 只接受日期字段，且操作符只能是 between（时间范围）
        if item.kind != "date" or not is_source_date_column(column):
            raise ValueError(f"源表筛选字段必须是日期或时间字段：{item.field}")
        if set(item.operators) != {"between"}:
            raise ValueError(f"源表日期筛选只支持时间范围：{item.field}")
        # 表必须在 SQL 里恰好出现一次，否则加 WHERE 条件会产生歧义
        matches = [
            entry for entry in referenced_tables
            if entry.name.casefold() == table_name.casefold()
        ]
        if len(matches) != 1:
            raise ValueError(f"源表字段未唯一出现在查询 SQL 中：{item.field}")
