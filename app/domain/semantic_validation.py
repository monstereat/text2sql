"""Deterministic checks that compare planned business intent with generated SQL."""

# 本模块是 Text2SQL 的“语义校验”层：SQLGlot 的 AST 安全校验负责拦截危险语句，
# 而这里回答另一个问题——“这条 SQL 真的答对了用户的问题吗”。
# 核心思路：把 LLM 生成的 SQL 解析成 SQLGlot 表达式树（AST，即树状的语法结构），
# 再与结构化查询意图（BusinessQuerySpec：指标/维度/筛选/时间/排序）逐项比对，
# 每项比对产出一条 SemanticCheck；调用方据此放行执行，或发起最多一次的“有界修复”。

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from app.domain.schemas import BusinessQuerySpec, QueryFilter, SemanticCheck
from app.domain.semantic_ast import (
    _contains_field,
    _field_key,
    _key,
    _literal_value,
    _matches_metric_expression,
    _metric_lookup,
    _resolve_column,
    _schema_relationships,
    _select_expressions,
    _table_aliases,
    _tables_in_expression,
)
from app.domain.semantic_filters import _has_filter
from app.domain.semantic_order import _has_relationship, _literal_int, _order_matches


def infer_time_range_field(sql: str, dialect: str, schema: list[dict[str, Any]]) -> str | None:
    """Infer a missing time field only when SQL has one unambiguous date predicate."""
    # 把 SQL 解析成 SQLGlot 表达式树；解析失败说明 SQL 本身有问题，直接放弃推断。
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except ParseError:
        return None
    # args 存放表达式树的各个子句（WHERE、GROUP BY 等）；没有 WHERE 就谈不上时间过滤。
    where = query.args.get("where")
    if not where:
        return None
    # 先建立“别名 → 真实表名”映射，后面把列还原成 表.列 时要用。
    aliases = _table_aliases(query)
    candidates: set[str] = set()
    # 第一轮：收集形如 列 比较符 'YYYY-MM-DD' 的条件，把其中的列记为候选日期字段。
    comparison_types = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
    for comparison in where.find_all(*comparison_types):
        # 比较两侧都看：一侧应是列，另一侧应是（或包含）日期字符串字面量。
        for side, other in ((comparison.this, comparison.expression), (comparison.expression, comparison.this)):
            literal_values = [
                _literal_value(value)
                for value in [other, *other.find_all(exp.Literal)]
                if isinstance(value, (exp.Literal, exp.Cast))
            ]
            if not any(
                isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ].*)?", value)
                for value in literal_values
            ):
                continue
            # 一侧可能是单个列，也可能是函数调用（如 DATE(created_at)），把其中所有列都收为候选。
            for column in ([side] if isinstance(side, exp.Column) else list(side.find_all(exp.Column))):
                candidates.add(_resolve_column(column, aliases))
    # 第二轮：BETWEEN '日期1' AND '日期2' 同样说明该列在按时间过滤。
    for between in where.find_all(exp.Between):
        literals = [
            _literal_value(between.args.get(key))
            for key in ("low", "high")
            if between.args.get(key) is not None
        ]
        if not any(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ].*)?", value) for value in literals):
            continue
        for column in ([between.this] if isinstance(between.this, exp.Column) else list(between.this.find_all(exp.Column))):
            candidates.add(_resolve_column(column, aliases))

    # 第三轮：拿候选列对照真实 Schema——只有 SQL 实际用到的表、列名或类型带日期特征的列才算数。
    valid = set()
    used_tables = set(aliases.values())
    for table in schema:
        table_name = str(table.get("name", "")).casefold()
        if table_name not in used_tables:
            continue
        for column in table.get("columns", []):
            column_name = str(column.get("name", "")).casefold()
            key = f"{table_name}.{column_name}"
            type_name = str(column.get("type", "")).casefold()
            if not any(candidate in {key, column_name} for candidate in candidates):
                continue
            if any(
                token in column_name or token in type_name
                for token in ("date", "time", "timestamp", "created_at", "updated_at")
            ):
                valid.add(key)
    # 只有恰好找到一个无歧义候选才返回；0 个或多个都不返回，避免误判。
    return next(iter(valid)) if len(valid) == 1 else None

def _is_inclusive_single_day(time_range: Any) -> bool:
    """判断时间范围是否是“起止同一天且结束日含边界”的完整单日范围。

    只有这种范围才允许用 `日期字段 = '某天'` 的等值条件等价表示上下界，
    供时间筛选校验时决定是否放宽为日期等值匹配。
    """
    if not time_range.start or not time_range.end or not time_range.end_inclusive:
        return False
    try:
        start = date.fromisoformat(time_range.start)
        end = date.fromisoformat(time_range.end)
    except ValueError:
        return False
    # 起止是同一天、且写法本身就是标准 ISO 日期（不含时间部分）才算完整单日。
    return start == end and start.isoformat() == time_range.start and end.isoformat() == time_range.end

def validate_sql_semantics(
    sql: str,
    spec: BusinessQuerySpec,
    dialect: str,
    schema: list[dict[str, Any]],
    catalog: dict[str, Any],
) -> list[SemanticCheck]:
    """逐项核对 SQL 和用户要求：统计项、分组字段、筛选、时间、排序和表关联。"""
    # 第一步：解析成表达式树；解析失败或不是 SELECT 语句直接判不通过。
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except ParseError:
        return [SemanticCheck(name="sql_parse", passed=False, detail="SQL 无法解析。")]
    if not isinstance(query, exp.Select):
        return [SemanticCheck(name="query_type", passed=False, detail="只支持 SELECT 查询。")]

    # 预处理：建立别名映射并读取唯一指标目录。
    aliases = _table_aliases(query)
    selected = _select_expressions(query)
    checks: list[SemanticCheck] = []
    metric_lookup = _metric_lookup(catalog.get("metrics", []))
    required_tables: set[str] = set()

    # —— 指标校验：确认 SQL 按语义目录定义的口径计算每个指标（如 SUM(orders.amount)）。
    for requested in spec.metrics:
        metric = metric_lookup.get(_key(requested))
        if metric is None:
            checks.append(SemanticCheck(name=f"metric:{requested}", passed=False, detail=f"指标 {requested} 不在语义目录中。"))
            continue
        # 在 SELECT 输出项里按指标名找别名，再递归比对表达式内容与目录口径是否一致。
        metric_name = str(metric.get("name", requested))
        alias_expr = selected.get(_key(metric_name))
        if alias_expr is None or not _matches_metric_expression(
            alias_expr, str(metric.get("expression", "")), dialect, aliases, schema, query
        ):
            checks.append(SemanticCheck(name=f"metric:{metric_name}", passed=False, detail=f"SQL 未按目录定义输出指标 {metric_name}。"))
        else:
            checks.append(SemanticCheck(name=f"metric:{metric_name}", passed=True, detail=f"SQL 指标表达式与 {metric_name} 的目录口径一致。"))
        # 顺便登记指标依赖的数据表，最后统一检查 SQL 是否全部引用。
        required_tables.update(_tables_in_expression(str(metric.get("expression", "")), dialect))
        # 目录若登记了指标的必需筛选（如 status = 'paid'），SQL 必须带上。
        required_filter = metric.get("filters")
        if required_filter:
            required_tables.update(_tables_in_expression(str(required_filter), dialect))
            passed = _has_filter(query, str(required_filter), dialect, aliases, include_joins=True)
            checks.append(SemanticCheck(
                name=f"metric_filter:{metric_name}",
                passed=passed,
                detail="指标必需筛选条件已应用。" if passed else f"SQL 缺少指标 {metric_name} 的必需筛选条件：{required_filter}。",
            ))

    # —— 维度校验：每个分组维度既要出现在 SELECT 里，也要参与 GROUP BY。
    for dimension in spec.dimensions:
        required = _field_key(dimension)
        present_in_select = any(_contains_field(expression, required, aliases) for expression in selected.values())
        group = query.args.get("group")
        # 聚合粒度：SELECT 里有聚合函数（SUM/COUNT 等）时，非聚合列必须进 GROUP BY，粒度才成立。
        has_aggregate = any(expression.find(exp.AggFunc) for expression in selected.values())
        present_in_group = not has_aggregate or bool(
            group
            and any(
                _contains_field(item, required, aliases)
                or (
                    isinstance(item, exp.Column)
                    and _key(item.name) in selected
                    and _contains_field(selected[_key(item.name)], required, aliases)
                )
                for item in group.expressions
            )
        )
        passed = present_in_select and present_in_group
        checks.append(SemanticCheck(
            name=f"dimension:{dimension}",
            passed=passed,
            detail="维度已输出并参与分组。" if passed else f"维度 {dimension} 必须出现在 SELECT 和 GROUP BY 中。",
        ))
        if "." in dimension:
            required_tables.add(dimension.split(".", 1)[0].lower())

    # —— 普通筛选校验：问题提到的每个筛选条件都要能在 SQL 中找到依据。
    for item in spec.filters:
        passed = _has_filter(query, item, dialect, aliases)
        checks.append(SemanticCheck(
            name=f"filter:{item.field}",
            passed=passed,
            detail="问题要求的筛选条件已应用。" if passed else f"SQL 缺少筛选条件 {item.field} {item.operator} {item.value!r}。",
        ))
        if "." in item.field:
            required_tables.add(item.field.split(".", 1)[0].lower())

    # —— 时间范围校验：结束边界允许两种等价写法：<= 当天，或 < 次日（整日包含）。
    if spec.time_range:
        time_filter = spec.time_range
        if not time_filter.field:
            checks.append(SemanticCheck(name="time_range", passed=False, detail="结构化时间范围缺少字段。"))
        else:
            start_passed = time_filter.start is None or _has_filter(
                query,
                QueryFilter(field=time_filter.field, operator=">=", value=time_filter.start),
                dialect,
                aliases,
                allow_date_equality=_is_inclusive_single_day(time_filter),
            )
            end_passed = time_filter.end is None
            if time_filter.end is not None and time_filter.field:
                end_filters = [
                    QueryFilter(
                        field=time_filter.field,
                        operator="<=" if time_filter.end_inclusive else "<",
                        value=time_filter.end,
                    )
                ]
                # 结束日期含边界时，额外接受“< 次日零点”这种等价写法。
                if time_filter.end_inclusive:
                    try:
                        end_date = date.fromisoformat(time_filter.end[:10])
                        end_filters.append(QueryFilter(
                            field=time_filter.field,
                            operator="<",
                            value=(end_date + timedelta(days=1)).isoformat(),
                        ))
                    except ValueError:
                        pass
                end_passed = any(
                    _has_filter(
                        query,
                        bound,
                        dialect,
                        aliases,
                        allow_date_equality=_is_inclusive_single_day(time_filter),
                    )
                    for bound in end_filters
                )
            passed = bool(time_filter.start or time_filter.end) and start_passed and end_passed
            checks.append(SemanticCheck(
                name="time_range",
                passed=passed,
                detail="时间范围上下界已应用。" if passed else f"SQL 未完整应用 {time_filter.field} 的时间范围。",
            ))
            if "." in time_filter.field:
                required_tables.add(time_filter.field.split(".", 1)[0].lower())

    # —— 排序校验：字段和方向都要与要求一致（如按销售额降序）。
    if spec.order_by:
        order = query.args.get("order")
        order_items = order.expressions if order else []
        for requested in spec.order_by:
            wanted = _field_key(requested.field)
            matched = any(
                _order_matches(order_item, wanted, requested.direction, aliases, selected)
                for order_item in order_items
            )
            checks.append(SemanticCheck(
                name=f"order:{requested.field}",
                passed=matched,
                detail="排序字段和方向一致。" if matched else f"SQL 未满足 {requested.field} {requested.direction.upper()} 排序要求。",
            ))

    # —— 行数限制校验：LIMIT 必须存在且数值不超过用户要求。
    if spec.limit is not None:
        limit = query.args.get("limit")
        passed = bool(limit and _literal_int(limit.expression) is not None and _literal_int(limit.expression) <= spec.limit)
        checks.append(SemanticCheck(
            name="limit",
            passed=passed,
            detail="查询行数限制不超过用户要求。" if passed else f"SQL 未满足最多返回 {spec.limit} 行的要求。",
        ))

    # —— 表与关系校验：指标/维度/时间用到的表都要出现，JOIN 关系只认真实 Schema 外键。
    if required_tables:
        actual_tables = set(aliases.values())
        present = required_tables.issubset(actual_tables)
        checks.append(SemanticCheck(
            name="required_tables",
            passed=present,
            detail="指标和维度所需的数据表均已引用。" if present else f"SQL 缺少所需表：{', '.join(sorted(required_tables - actual_tables))}。",
        ))
        for relation in _schema_relationships(schema):
            source = relation["source"]
            target = relation["target"]
            if source in required_tables and target in required_tables:
                passed = all(
                    _has_relationship(query, join, dialect)
                    for join in relation["joins"]
                )
                checks.append(SemanticCheck(
                    name=f"relationship:{source}:{target}",
                    passed=passed,
                    detail="关联条件符合数据库外键。" if passed else f"SQL 未按数据库外键连接 {source} 和 {target}。",
                ))
    # 问题没有任何可核对约束时，视为整体通过。
    return checks or [SemanticCheck(name="semantic_spec", passed=True, detail="问题未指定可验证的语义约束。")]

def validate_result_shape(
    spec: BusinessQuerySpec, columns: list[str], sql: str | None = None, dialect: str = "sqlite"
) -> list[SemanticCheck]:
    """查询完成后检查结果列，确认用户要看的统计项和分组字段确实返回了。"""
    # 结果列名统一规范化成小写集合，方便比对。
    available = {_key(column) for column in columns}
    checks = []
    for metric in spec.metrics:
        passed = _key(metric) in available
        checks.append(SemanticCheck(
            name=f"result_metric:{metric}",
            passed=passed,
            detail="结果包含计划指标。" if passed else f"查询结果缺少计划指标列 {metric}。",
        ))
    for dimension in spec.dimensions:
        field = dimension.rsplit(".", 1)[-1]
        # 维度输出可能带别名（如 DATE_TRUNC(...) AS order_month），先从 SQL 里找出这些候选名。
        output_names = {_key(field)}
        if sql:
            try:
                query = sqlglot.parse_one(sql, read=dialect)
                for item in query.expressions:
                    expression = item.this if isinstance(item, exp.Alias) else item
                    if any(_key(column.name) == _key(field) for column in expression.find_all(exp.Column)):
                        output_names.add(_key(item.alias) if isinstance(item, exp.Alias) else _key(field))
            except ParseError:
                pass
        passed = bool(output_names & available)
        checks.append(SemanticCheck(
            name=f"result_dimension:{dimension}",
            passed=passed,
            detail="结果包含计划维度。" if passed else f"查询结果缺少计划维度列 {field}。",
        ))
    return checks
