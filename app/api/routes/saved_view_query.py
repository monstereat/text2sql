import re
from datetime import date, datetime
from decimal import Decimal

import sqlglot
from fastapi import APIRouter, HTTPException

from app.api.routes.filter_values import parse_decimal_filter
from app.api.routes.saved_view_filters import saved_view_filter_dsl
from app.api.routes.sql_execution import execute_readonly_via_tool
from app.config import get_settings
from app.domain.query_registry import get_catalog
from app.domain.schemas import (
    BusinessQuerySpec,
)
from app.domain.semantic_layer import get_semantic_catalog
from app.domain.semantic_validation import (
    validate_result_shape,
    validate_sql_semantics,
)
from app.domain.sql_guard import validate_select
from app.infrastructure.database import get_schema

router = APIRouter()


def validated_saved_view_query(request, engine, settings):
    """保存/预览前的完整校验：安全校验 → 语义校验 → 试执行 → 结果结构校验。

    返回通过校验的 SQL、输出列名和各列类型；任一步失败都会抛出 HTTPException。
    """
    # 安全校验（SQLGlot AST 级）：只放行单条只读 SELECT 并对齐行数上限
    safe_sql = saved_view_base_sql(
        request.sql, request.query_spec, engine.dialect.name, settings.query_max_rows
    )
    # 语义校验：查询结果要能支撑声明的业务意图（指标/维度等）
    checks = validate_sql_semantics(
        safe_sql,
        request.query_spec,
        engine.dialect.name,
        get_schema(),
        {**get_catalog(), **get_semantic_catalog()},
    )
    errors = [check.detail for check in checks if not check.passed]
    if errors:
        raise HTTPException(
            status_code=422,
            detail="查询未通过语义校验，不能保存：" + "；".join(errors),
        )
    # 真实执行一遍：确认 SQL 在当前库能跑通，同时取回实际输出列用于后续校验
    columns, rows, _ = execute_readonly_via_tool(
        engine,
        safe_sql,
        settings.query_max_rows,
        settings.query_timeout_seconds,
    )
    # 结果结构校验：实际返回的列要覆盖业务意图要求的字段
    result_checks = validate_result_shape(
        request.query_spec, columns, safe_sql, engine.dialect.name
    )
    result_errors = [check.detail for check in result_checks if not check.passed]
    if result_errors:
        raise HTTPException(
            status_code=422,
            detail="查询结果不符合业务意图，不能保存：" + "；".join(result_errors),
        )
    # 重名列会让筛选/排序产生歧义，直接拒绝保存
    if len(columns) != len(set(columns)):
        raise HTTPException(status_code=422, detail="查询结果存在重名字段，请先调整查询列别名。")
    # 全部校验通过后，按实际数据推断各列类型
    return safe_sql, columns, column_kinds(columns, rows)


def saved_view_base_sql(sql, query_spec, dialect, max_rows):
    """校验保存的 SQL，并在必要时剥掉与系统上限相同的 LIMIT，保证筛选/计数不被截断。"""
    # 安全校验：只允许单条只读 SELECT，并强制对齐行数上限
    safe_sql = validate_select(sql, dialect, max_rows)
    # 业务意图未限定行数、而 SQL 末尾 LIMIT 恰好等于系统上限时，视为系统注入的
    # 截断而非用户意图，需要去掉，否则后续筛选和计数会被这个 LIMIT 截断
    if query_spec.limit is None:
        # sqlglot.parse_one 把 SQL 文本解析成 AST（抽象语法树），read 指定数据库方言
        query = sqlglot.parse_one(safe_sql, read=dialect)
        limit = query.args.get("limit")
        if limit is not None:
            expression = limit.expression
            # 只处理“LIMIT 数字字面量”且值恰好等于上限的情况
            if (
                isinstance(expression, sqlglot.exp.Literal)
                and expression.is_number
                and int(expression.this) == max_rows
            ):
                # 直接在 AST 上移除 LIMIT 节点，再按方言序列化回 SQL 文本
                query.set("limit", None)
                safe_sql = query.sql(dialect=dialect)
    return safe_sql


def saved_view_schema_signature(sql, dialect, schema):
    """记录 SQL 引用表的列名和数据库类型，供常用视图运行时发现结构变化。"""
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.ParseError as exc:
        raise ValueError("查询 SQL 无法解析，不能检查源表结构。") from exc

    referenced_tables = {
        table.name.casefold()
        for table in query.find_all(sqlglot.exp.Table)
        if table.name
    }
    signature = []
    for table in schema:
        if not isinstance(table, dict):
            continue
        table_name = str(table.get("name", ""))
        if not table_name or table_name.casefold() not in referenced_tables:
            continue
        columns = [
            {
                "name": str(column.get("name", "")),
                "type": " ".join(str(column.get("type", "")).upper().split()),
            }
            for column in table.get("columns", [])
            if isinstance(column, dict) and column.get("name")
        ]
        signature.append({
            "table": table_name,
            "columns": sorted(columns, key=lambda column: column["name"].casefold()),
        })
    return sorted(signature, key=lambda table: table["table"].casefold())


def column_kinds(columns, rows):
    """根据实际数据推断每列类型（number/date/text），决定该列可用哪些筛选操作符。"""
    kinds = {}
    for column in columns:
        # 只看非空值，空值不参与类型判断
        values = [row.get(column) for row in rows if row.get(column) is not None]
        if not values:
            # 整列为空时按列名猜测：像 created_at/更新时间 这类命名归为 date，否则 text
            kinds[column] = "date" if re.search(
                r"(?:created|updated|create|update)[_ ]?(?:at|time|date)|创建时间|更新时间",
                column,
                re.IGNORECASE,
            ) else "text"
        # 所有值都是数字（布尔除外）→ number
        elif all(isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) for value in values):
            kinds[column] = "number"
        # 所有值都是日期对象，或都是 YYYY-MM-DD 形式的字符串 → date
        elif all(isinstance(value, (date, datetime)) for value in values) or all(
            isinstance(value, str)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T].*)?", value)
            for value in values
        ):
            kinds[column] = "date"
        # 所有值都是数字字符串（数据库返回文本型数字时）→ number
        elif all(isinstance(value, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", value) for value in values):
            kinds[column] = "number"
        else:
            kinds[column] = "text"
    return kinds


def saved_view_source(view, request, engine, filter_dsl=None, base_sql=None):
    """按用户确认的筛选规则构造查询，并单独传入筛选值，避免值被当作 SQL 执行。"""
    dialect = engine.dialect.name
    # 外层查询统一用带转义的 saved_view 别名指代子查询
    alias = engine.dialect.identifier_preparer.quote_identifier("saved_view")
    # 直接复用运行接口已经过安全校验的 SQL；其他调用方未传入时再自行校验
    if base_sql is None:
        base_sql = saved_view_base_sql(
            view["sql"], BusinessQuerySpec.model_validate(view["query_spec"]),
            dialect, min(get_settings().query_max_rows, 1000),
        )
    conditions = []  # 外层 WHERE 的各个条件片段，最后用 AND 连接
    parameters = {}  # 绑定参数字典：筛选值不拼进 SQL 文本，运行时单独传入
    if request.search:
        # 全文检索：对每个输出列做 LIKE，任一列命中即算匹配（OR 连接）
        search_fields = [
            f"CAST({alias}.{engine.dialect.identifier_preparer.quote_identifier(column)} AS VARCHAR) LIKE :_search"
            for column in view["columns"]
        ]
        if search_fields:
            conditions.append("(" + " OR ".join(search_fields) + ")")
            # LIKE 的 % 通配符写在参数值里，检索词本身作为绑定参数传入
            parameters["_search"] = f"%{request.search}%"
    filter_dsl = filter_dsl or saved_view_filter_dsl(view, dialect, get_schema())
    filter_fields = {item.field: item for item in filter_dsl.filters}
    # 普通输出列筛选：先确认字段和操作符都在 DSL 允许范围内，再按类型生成条件
    for index, item in enumerate(request.filters):
        definition = filter_fields.get(item.field)
        if not definition:
            raise ValueError(f"筛选字段未配置在 DSL 中：{item.field}")
        if item.operator not in definition.operators:
            raise ValueError(f"筛选操作符未配置在 DSL 中：{item.field} {item.operator}")
        field = f"{alias}.{engine.dialect.identifier_preparer.quote_identifier(item.field)}"
        parameter = f"_filter_{index}"  # 每个条件一个独立参数名，避免互相覆盖
        kind = view.get("column_kinds", {}).get(item.field, "text")
        if item.operator == "contains":
            # 包含匹配：把列转成文本后 LIKE
            conditions.append(f"CAST({field} AS VARCHAR) LIKE :{parameter}")
            parameters[parameter] = f"%{item.value}%"
        elif item.operator == "equals":
            # 等值：数字列按 DECIMAL 比较，其他列按文本比较
            if kind == "number":
                parameters[parameter] = str(parse_decimal_filter(item.value))
                conditions.append(f"CAST({field} AS DECIMAL) = CAST(:{parameter} AS DECIMAL)")
            else:
                conditions.append(f"CAST({field} AS VARCHAR) = :{parameter}")
                parameters[parameter] = item.value
        else:
            # gte/lte 比较：数字按 DECIMAL；日期用字符串比较（ISO 格式可直接比大小），
            # 纯日期作上界时补 T\uffff 把当天所有时刻包含进来（整日包含）
            operator = ">=" if item.operator == "gte" else "<="
            if kind == "number":
                parameters[parameter] = str(parse_decimal_filter(item.value))
                conditions.append(f"CAST({field} AS DECIMAL) {operator} CAST(:{parameter} AS DECIMAL)")
            elif kind == "date":
                try:
                    date.fromisoformat(item.value[:10])
                except ValueError as exc:
                    raise ValueError("日期筛选值应使用 YYYY-MM-DD 格式。") from exc
                conditions.append(f"CAST({field} AS VARCHAR) {operator} :{parameter}")
                parameters[parameter] = (
                    f"{item.value[:10]}T\uffff"
                    if item.operator == "lte" and len(item.value) == 10
                    else item.value
                )
            else:
                conditions.append(f"CAST({field} AS VARCHAR) {operator} :{parameter}")
                parameters[parameter] = item.value
    date_ranges = [*request.date_ranges]
    if request.date_range:
        # 兼容旧字段：单个 date_range 并入列表统一处理
        date_ranges.append(request.date_range)
    source_filter_fields = {item.field: item for item in filter_dsl.source_filters}
    output_date_fields = {
        item.field for item in filter_dsl.filters
        if item.kind == "date" and "between" in item.operators
    }
    # 日期范围分两类：源表字段在聚合前过滤原始数据（保持结果聚合粒度），
    # 输出列字段在聚合后过滤结果行
    source_date_ranges = []
    output_date_ranges = []
    for date_range in date_ranges:
        if date_range.field in source_filter_fields:
            source_date_ranges.append(date_range)
        elif date_range.field in output_date_fields:
            output_date_ranges.append(date_range)
        else:
            raise ValueError(f"日期字段未配置在 DSL 中：{date_range.field}")
    # 源表日期条件用 SQLGlot 改写进子查询内部（聚合前生效）
    base_sql, source_parameters = apply_source_date_ranges(
        base_sql, source_date_ranges, source_filter_fields, dialect
    )
    parameters.update(source_parameters)
    # 把改写后的基础 SQL 包成子查询，外层再叠加筛选/排序/分页
    source = f"FROM ({base_sql}) AS {alias}"
    # 输出列的日期范围加在外层 WHERE（聚合后生效）
    for index, date_range in enumerate(output_date_ranges):
        definition = filter_fields.get(date_range.field)
        if not definition or definition.kind != "date" or "between" not in definition.operators:
            raise ValueError(f"日期字段未配置在 DSL 中：{date_range.field}")
        field = f"{alias}.{engine.dialect.identifier_preparer.quote_identifier(date_range.field)}"
        if date_range.start:
            parameter = f"_date_{index}_start"
            conditions.append(f"CAST({field} AS VARCHAR) >= :{parameter}")
            parameters[parameter] = date_range.start.isoformat()
        if date_range.end:
            parameter = f"_date_{index}_end"
            conditions.append(f"CAST({field} AS VARCHAR) <= :{parameter}")
            # 结束日期补 T\uffff：大于当天任意时刻的完整时间戳，实现整日包含
            parameters[parameter] = f"{date_range.end.isoformat()}T\uffff"
    # 所有条件用 AND 连接；没有任何条件时不加 WHERE
    where_sql = " WHERE " + " AND ".join(conditions) if conditions else ""
    return source, where_sql, parameters


def apply_source_date_ranges(sql, date_ranges, source_filter_fields, dialect):
    """把日期筛选加在统计前，按原始数据筛选，同时保留查询原有的分组方式。"""
    if not date_ranges:
        return sql, {}
    # 解析成 AST 后逐个把日期条件追加到 WHERE，不改动 SELECT/GROUP BY 等结构
    query = sqlglot.parse_one(sql, read=dialect)
    table_nodes = list(query.find_all(sqlglot.exp.Table))
    parameters = {}
    for index, date_range in enumerate(date_ranges):
        definition = source_filter_fields.get(date_range.field)
        if not definition or definition.kind != "date" or "between" not in definition.operators:
            raise ValueError(f"源表日期字段未配置在 DSL 中：{date_range.field}")
        table_name, column_name = date_range.field.split(".")
        # 目标表必须在查询里恰好出现一次，否则条件会作用到错误来源
        matches = [item for item in table_nodes if item.name.casefold() == table_name.casefold()]
        if len(matches) != 1:
            raise ValueError(f"源表日期字段未唯一出现在查询 SQL 中：{date_range.field}")
        source_table = matches[0].alias_or_name
        # 构造指向该表该列的 AST 节点
        column = sqlglot.exp.column(column_name, table=source_table)
        predicates = []
        if date_range.start:
            parameter = f"_source_date_{index}_start"
            parameters[parameter] = date_range.start.isoformat()
            # 用占位符节点生成 “列 >= :参数” 的 AST 片段，值仍走绑定参数
            predicates.append(sqlglot.exp.GTE(
                this=column.copy(), expression=sqlglot.exp.Placeholder(this=parameter)
            ))
        if date_range.end:
            parameter = f"_source_date_{index}_end"
            parameters[parameter] = f"{date_range.end.isoformat()}T\uffff"
            predicates.append(sqlglot.exp.LTE(
                this=column.copy(), expression=sqlglot.exp.Placeholder(this=parameter)
            ))
        # 多个谓词（起止范围）用 AND 组合成一个条件表达式
        condition = predicates[0]
        for predicate in predicates[1:]:
            condition = sqlglot.exp.and_(condition, predicate)
        # copy=False：直接在原 AST 上追加 WHERE，省去多余拷贝
        query = query.where(condition, copy=False)
    return query.sql(dialect=dialect), parameters
