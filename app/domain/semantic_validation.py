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


# 角色说明：当查询意图只有时间起止日期、没指明过滤哪个日期字段时，调用方用它从
# SQL 谓词和真实数据库 Schema 中自动推断该字段（结果写回 spec.time_range.field）。
# 推断不到或候选有歧义时返回 None，宁可放弃也不猜错。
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


# 角色说明：本模块的主入口，在 SQL 执行前调用。逐项核对 LLM 生成的 SQL 是否落实了
# 结构化意图 spec 的每条要求——指标口径、分组维度、筛选条件、时间范围、排序、行数限制、
# 所需数据表及表间关系；每项产出一条 SemanticCheck，调用方据此放行或发起一次有界修复。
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


# 角色说明：SQL 执行成功后调用的事后校验。拿真实返回的列名，
# 确认计划中的指标和维度确实出现在结果里，防止“SQL 能跑但答非所问”。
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


def _metric_lookup(metrics: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """建立“指标名/中文名/别名 → 指标定义”的查找表；键统一经 _key 规范化，大小写无关。"""
    lookup = {}
    for metric in metrics:
        for value in (metric.get("name"), metric.get("label"), *metric.get("aliases", [])):
            if value:
                lookup[_key(str(value))] = metric
    return lookup


def _schema_relationships(schema: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Read join relationships only from foreign keys reported by the live database schema."""
    relationships = []
    for table in schema:
        source = str(table.get("name", "")).casefold()
        for relation in table.get("relationships", []):
            target = str(relation.get("references_table", "")).casefold()
            columns = relation.get("columns", [])
            referenced_columns = relation.get("references_columns", [])
            if not source or not target or not columns or len(columns) != len(referenced_columns):
                continue
            joins = [
                f"{source}.{column} = {target}.{referenced_column}"
                for column, referenced_column in zip(columns, referenced_columns)
            ]
            relationships.append({"source": source, "target": target, "joins": joins})
    return relationships


def _select_expressions(query: exp.Select) -> dict[str, exp.Expression]:
    """收集 SELECT 输出项，返回“别名或列名 → 表达式”映射，供指标/维度/排序比对复用。"""
    expressions = {}
    for item in query.expressions:
        expression = item.this if isinstance(item, exp.Alias) else item
        alias = item.alias if isinstance(item, exp.Alias) else ""
        if alias:
            expressions[_key(alias)] = expression
        # 没有别名的普通列也按列名登记一份，保证 ORDER BY 直接引用列名时能查到。
        if isinstance(expression, exp.Column):
            expressions.setdefault(_key(expression.name), expression)
    return expressions


def _matches_metric_expression(
    actual: exp.Expression,
    expected: str,
    dialect: str,
    aliases: dict[str, str],
    schema: list[dict[str, Any]],
    query: exp.Select,
) -> bool:
    """比对 SQL 输出的指标表达式与目录定义是否等价：两边规范化后比较文本。"""
    # 目录表达式可能带 WHERE 说明文字，比较时只取表达式主体。
    expected = expected.split(" where ", 1)[0]
    try:
        expected_expression = sqlglot.parse_one(expected, read=dialect)
    except ParseError:
        return False
    # 两边都必须恰好有一个聚合函数，且函数类型相同（如都是 SUM、都是 COUNT）。
    actual_aggregates = list(actual.find_all(exp.AggFunc))
    expected_aggregates = list(expected_expression.find_all(exp.AggFunc))
    if not actual_aggregates or not expected_aggregates:
        return False
    actual_aggregate, expected_aggregate = actual_aggregates[0], expected_aggregates[0]
    if len(actual_aggregates) != 1 or len(expected_aggregates) != 1:
        return False
    if type(actual_aggregate) is not type(expected_aggregate):
        return False
    actual_expression = actual.copy()
    actual_aggregate = next(actual_expression.find_all(exp.AggFunc))
    expected_argument = expected_aggregate.this
    # 等价放宽：没有外连接时，COUNT(*) 与 COUNT(非空列) 统计结果相同，允许替换后再比。
    if (
        isinstance(actual_aggregate, exp.Count)
        and isinstance(actual_aggregate.this, exp.Star)
        and not isinstance(expected_argument, exp.Distinct)
        and not isinstance(expected_argument, exp.Star)
        and _metric_count_column_is_non_nullable(expected_argument, schema, aliases, query)
    ):
        actual_aggregate.set("this", expected_argument.copy())
    # 统一表前缀后比较文本，相等即认为口径一致。
    return _normalize_metric_expression(actual_expression, aliases) == _normalize_metric_expression(
        expected_expression, {}
    )


def _metric_count_column_is_non_nullable(
    argument: exp.Expression,
    schema: list[dict[str, Any]],
    aliases: dict[str, str],
    query: exp.Select,
) -> bool:
    """判断 COUNT 的参数列是否必然非空（主键或 NOT NULL 列）。

    只有列非空且查询不含 LEFT/RIGHT/FULL 外连接时，COUNT(列) 才等价于 COUNT(*)。
    """
    # 外连接会产生 NULL 行，COUNT(列) 会比 COUNT(*) 少，此时不能做等价替换。
    if any(str(join.args.get("side") or "").upper() in {"LEFT", "RIGHT", "FULL"} for join in query.find_all(exp.Join)):
        return False
    columns = list(argument.find_all(exp.Column))
    if len(columns) != 1:
        return False
    column = columns[0]
    table_name = aliases.get(column.table.casefold(), column.table.casefold()) if column.table else ""
    if not table_name and len(set(aliases.values())) == 1:
        table_name = next(iter(set(aliases.values())))
    for table in schema:
        if str(table.get("name", "")).casefold() != table_name:
            continue
        for field in table.get("columns", []):
            if str(field.get("name", "")).casefold() == column.name.casefold():
                return bool(field.get("primary_key")) or field.get("nullable") is False
    return False


# “别名解析”示例：把 t.amount 里的别名 t 还原成真实表名，这是两条等价 SQL 能比较相等的前提。
def _normalize_metric_expression(
    expression: exp.Expression, aliases: dict[str, str]
) -> exp.Expression:
    """把表达式中列的表前缀统一为真实表名（无前缀的单表列也补上），返回规范化副本。"""
    normalized = expression.copy()
    for column in normalized.find_all(exp.Column):
        if column.table:
            canonical_table = aliases.get(column.table.casefold(), column.table.casefold())
        elif len(set(aliases.values())) == 1:
            canonical_table = next(iter(set(aliases.values())))
        else:
            continue
        column.set("table", exp.to_identifier(canonical_table))
    return normalized


def _tables_in_expression(expression: str, dialect: str) -> set[str]:
    """解析一段表达式文本，返回其中引用到的表名集合（解析失败返回空集合）。"""
    try:
        parsed = sqlglot.parse_one(expression, read=dialect)
    except ParseError:
        return set()
    return {column.table.lower() for column in parsed.find_all(exp.Column) if column.table}


# 别名解析的基础：每个表登记两条映射——“真实表名 → 真实表名”与“别名 → 真实表名”。
def _table_aliases(query: exp.Select) -> dict[str, str]:
    """收集 FROM/JOIN 里的所有表，返回“别名或表名 → 真实表名”的映射。"""
    aliases = {}
    for table in query.find_all(exp.Table):
        name = table.name.lower()
        aliases[name] = name
        aliases[table.alias_or_name.lower()] = name
    return aliases


def _field_key(field: str) -> str:
    """规范化“表.列”形式的字段名：两段分别去引号并转小写，得到统一比较用的键。"""
    return ".".join(_key(part) for part in field.split(".", 1))


def _key(value: str) -> str:
    """去掉首尾空白和常见引号后转小写，实现大小写与引号写法无关的标识符比较。"""
    return value.strip().strip('"`[]').casefold()


def _resolve_column(column: exp.Column, aliases: dict[str, str]) -> str:
    """把列解析成规范的“表.列”字符串：有前缀就还原成真实表名，单表无前缀只返回列名。"""
    table = aliases.get(column.table.lower(), column.table.lower()) if column.table else ""
    return f"{table}.{_key(column.name)}" if table else _key(column.name)


def _field_matches_column(column: exp.Column, expected: str, aliases: dict[str, str]) -> bool:
    """判断某个列节点是否就是期望字段，容忍 SQL 里省略表前缀的写法。"""
    normalized = _field_key(expected)
    if _resolve_column(column, aliases) == normalized:
        return True
    if "." not in normalized:
        return _key(column.name) == normalized
    # 列没写表前缀、且整个查询恰好只用了期望的这张表时，也视为同一列。
    expected_table, expected_column = normalized.split(".", 1)
    used_tables = set(aliases.values())
    return (
        not column.table
        and used_tables == {expected_table}
        and _key(column.name) == expected_column
    )


# find_all 是 SQLGlot 的 AST 遍历方式：在表达式子树中深度优先找出所有指定类型的节点。
def _contains_field(expression: exp.Expression, required: str, aliases: dict[str, str]) -> bool:
    """遍历表达式子树中的所有列节点，只要有一个匹配期望字段就返回 True。"""
    return any(_field_matches_column(column, required, aliases) for column in expression.find_all(exp.Column))


def _literal_value(expression: exp.Expression) -> Any:
    """从 SQLGlot 字面量节点取出对应的 Python 值（字符串/数字/布尔/NULL），取不到返回 None。"""
    if isinstance(expression, exp.Literal):
        if expression.is_string:
            return expression.this
        try:
            return float(expression.this) if "." in expression.this else int(expression.this)
        except ValueError:
            return expression.this
    if isinstance(expression, exp.Boolean):
        return expression.this.lower() == "true"
    if isinstance(expression, exp.Null):
        return None
    return None


# 结构化筛选的操作符名 → SQLGlot 对应比较表达式节点类型的映射。
_OPERATORS: dict[str, type[exp.Expression]] = {
    "=": exp.EQ,
    "!=": exp.NEQ,
    ">": exp.GT,
    ">=": exp.GTE,
    "<": exp.LT,
    "<=": exp.LTE,
}


def _matches_filter(
    expression: exp.Expression,
    requested: QueryFilter,
    aliases: dict[str, str],
    allow_date_equality: bool = False,
) -> bool:
    """判断单个谓词是否蕴含请求的筛选条件（谓词为真时请求的条件必然也成立）。"""
    operator_type = _OPERATORS.get(requested.operator)
    comparison_types = (operator_type,) if operator_type else ()
    # A date equality is a valid lower and upper bound for an inclusive
    # single-day range, including DATE(timestamp_column) = 'YYYY-MM-DD'.
    if allow_date_equality and requested.operator in {">=", "<=", ">", "<"}:
        comparison_types += (exp.EQ,)
    comparisons = (expression,) if type(expression) in comparison_types else ()
    for comparison in comparisons:
        left = comparison.this
        right = comparison.expression
        left_columns = [left] if isinstance(left, exp.Column) else list(left.find_all(exp.Column))
        right_columns = [right] if isinstance(right, exp.Column) else list(right.find_all(exp.Column))
        # 允许字面量在左、列在右的写法（如 '2024-01-01' <= created_at），但要求方向翻转后一致。
        if not left_columns and right_columns and isinstance(left, exp.Literal):
            left, right = right, left
            left_columns = right_columns
            reversed_operator = {
                exp.GT: exp.LT,
                exp.GTE: exp.LTE,
                exp.LT: exp.GT,
                exp.LTE: exp.GTE,
            }.get(operator_type)
            if reversed_operator and type(comparison) is not reversed_operator:
                continue
        if (
            allow_date_equality
            and type(comparison) is exp.EQ
            and requested.operator in {">=", "<=", ">", "<"}
        ):
            # Only DATE(field) = same-day bounds are equivalent to a range.
            left_text = left.sql(dialect="sqlite").strip().casefold()
            if not left_text.startswith("date("):
                continue
            if str(_literal_value(right)) != str(requested.value):
                continue
            date_comparison = True
        else:
            date_comparison = False
        for column in left_columns:
            same_field = _field_matches_column(column, requested.field, aliases)
            if same_field and (
                date_comparison
                or _literal_value(right) == requested.value
                or str(_literal_value(right)) == str(requested.value)
            ):
                return True
    # BETWEEN low AND high 等价于 >= low 且 <= high，按对应边界匹配即可。
    if requested.operator in {">=", ">", "<=", "<"}:
        for between in ([expression] if isinstance(expression, exp.Between) else []):
            columns = [between.this] if isinstance(between.this, exp.Column) else list(between.this.find_all(exp.Column))
            for column in columns:
                same_field = _field_matches_column(column, requested.field, aliases)
                if not same_field:
                    continue
                boundary = between.args.get("low") if requested.operator in {">=", ">"} else between.args.get("high")
                if boundary is not None and str(_literal_value(boundary)) == str(requested.value):
                    return requested.operator in {">=", "<="}
    # IN 筛选：列匹配，且从表达式里取出的值列表与请求一致。
    if requested.operator in {"in", "not_in"}:
        candidates = [expression] if isinstance(expression, exp.In) else []
        for node in candidates:
            if (
                isinstance(node, exp.In)
                and isinstance(node.this, exp.Column)
                and _field_matches_column(node.this, requested.field, aliases)
            ):
                actual = [_literal_value(value) for value in node.expressions]
                if actual == requested.value:
                    return True
    # LIKE 模糊匹配：要求模式字符串完全一致。
    if requested.operator == "like":
        for node in ([expression] if isinstance(expression, exp.Like) else []):
            if isinstance(node.this, exp.Column) and _field_matches_column(node.this, requested.field, aliases):
                return str(requested.value) == str(_literal_value(node.expression))
    return False


def _has_filter(
    query: exp.Select,
    requested: QueryFilter | str,
    dialect: str,
    aliases: dict[str, str],
    include_joins: bool = False,
    allow_date_equality: bool = False,
) -> bool:
    """在整个查询中寻找“请求的筛选条件已被应用”的证据。

    证据来源：WHERE 子句，以及 include_joins=True 时的 JOIN ON 条件——
    内连接的 ON 与 WHERE 在过滤效果上等价。
    """
    # 请求为字符串时（目录里的筛选 SQL），先解析成若干 QueryFilter，要求全部满足。
    if isinstance(requested, QueryFilter):
        filter_spec = requested
    else:
        try:
            parsed = sqlglot.parse_one(requested, read=dialect)
        except ParseError:
            return False
        filter_specs = _required_filter_specs(parsed)
        if not filter_specs:
            return False
        return all(
            _has_filter(
                query,
                item,
                dialect,
                aliases,
                include_joins=include_joins,
                allow_date_equality=allow_date_equality,
            )
            for item in filter_specs
        )

    # WHERE 是第一处证据；内连接的 ON 也算（过滤效果等价），LEFT 连接仅当筛被连接表的字段时算。
    predicates = [query.args.get("where")]
    if include_joins:
        expected_table = filter_spec.field.split(".", 1)[0].casefold() if "." in filter_spec.field else ""
        for join in query.find_all(exp.Join):
            condition = join.args.get("on")
            if condition is None:
                continue
            join_side = str(join.args.get("side") or "").upper()
            join_kind = str(join.args.get("kind") or "").upper()
            if join_side == "LEFT":
                joined = join.this
                joined_table = (
                    aliases.get(joined.alias_or_name.casefold(), joined.name.casefold())
                    if isinstance(joined, exp.Table)
                    else ""
                )
                if expected_table and expected_table == joined_table:
                    predicates.append(condition)
            elif not join_side and join_kind in {"", "INNER"}:
                predicates.append(condition)
    return any(
        predicate is not None
        and _predicate_implies_filter(predicate, filter_spec, aliases, allow_date_equality)
        for predicate in predicates
    )


def _required_filter_specs(expression: exp.Expression) -> list[QueryFilter] | None:
    """把目录登记的筛选 SQL（如 orders.status = 'paid'）解析成 QueryFilter 列表。

    仅支持纯 AND 连接的简单比较；遇到 OR 或复杂结构返回 None，表示无法可靠判定。
    """
    if isinstance(expression, (exp.Where, exp.Having)):
        return _required_filter_specs(expression.this)
    if isinstance(expression, exp.And):
        left = _required_filter_specs(expression.this)
        right = _required_filter_specs(expression.expression)
        return [*left, *right] if left and right else None
    # OR 会削弱约束（无法要求所有分支同时成立），直接放弃判定。
    if isinstance(expression, exp.Or):
        return None

    operator_names = {
        exp.EQ: "=", exp.NEQ: "!=", exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<="
    }
    operator = next((kind for kind in operator_names if type(expression) is kind), None)
    if operator is None:
        return None
    left = expression.this
    right = expression.expression
    columns = [left] if isinstance(left, exp.Column) else []
    value = _literal_value(right)
    # 字面量在左、列在右时交换两侧并翻转比较符方向。
    if not columns and isinstance(right, exp.Column):
        columns = [right]
        value = _literal_value(left)
        operator = {
            exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE
        }.get(operator, operator)
    if not columns or value is None and not isinstance(left if columns[0] is right else right, exp.Null):
        return None
    column = columns[0]
    field = f"{column.table + '.' if column.table else ''}{column.name}"
    return [QueryFilter(field=field, operator=operator_names[operator], value=value)]


def _predicate_implies_filter(
    predicate: exp.Expression,
    requested: QueryFilter,
    aliases: dict[str, str],
    allow_date_equality: bool = False,
) -> bool:
    """递归判断一个布尔谓词是否蕴含请求的筛选条件（按 AND/OR/NOT 分别处理）。"""
    if isinstance(predicate, (exp.Where, exp.Having)):
        return _predicate_implies_filter(predicate.this, requested, aliases, allow_date_equality)
    # AND：任意一支分支蕴含即可（整条条件为真时该分支必为真）。
    if isinstance(predicate, exp.And):
        return _predicate_implies_filter(
            predicate.this, requested, aliases, allow_date_equality
        ) or _predicate_implies_filter(
            predicate.expression, requested, aliases, allow_date_equality
        )
    # OR：必须两支分支都蕴含（否则可能只走到不含该筛选的那一支）。
    if isinstance(predicate, exp.Or):
        return all(
            _predicate_implies_filter(branch, requested, aliases, allow_date_equality)
            for branch in (predicate.this, predicate.expression)
        )
    # NOT (col IN (...)) 等价于 NOT_IN 筛选，这是唯一支持的 NOT 形式。
    if isinstance(predicate, exp.Not):
        if requested.operator == "not_in":
            return _matches_filter(
                predicate.this,
                QueryFilter(field=requested.field, operator="in", value=requested.value),
                aliases,
                allow_date_equality,
            )
        return False
    return _matches_filter(predicate, requested, aliases, allow_date_equality)


def _order_matches(
    order_item: exp.Expression,
    field: str,
    direction: str,
    aliases: dict[str, str],
    selected: dict[str, exp.Expression],
) -> bool:
    """判断一个 ORDER BY 项是否满足要求的排序字段与方向（支持多种引用写法）。"""
    expression = order_item.this if isinstance(order_item, exp.Ordered) else order_item
    # 先比方向：ORDER BY 未写 ASC/DESC 时默认升序。
    actual_direction = "desc" if isinstance(order_item, exp.Ordered) and order_item.args.get("desc") else "asc"
    if actual_direction != direction.lower():
        return False
    # 情形一：ORDER BY 的表达式与某个 SELECT 输出项完全相同（如按聚合指标排序）。
    target = selected.get(field)
    if target is not None and _normalize_metric_expression(expression, aliases) == (
        _normalize_metric_expression(target, aliases)
    ):
        return True
    # 情形二：按日期函数排序（如 DATE_TRUNC），要求 SELECT 里有完全相同的表达式。
    if isinstance(expression, exp.Func) and expression.sql_name() in {
        "DATE", "DATE_TRUNC", "TIMESTAMP_TRUNC", "TIME_TO_STR", "TS_OR_DS_TO_DATE",
    }:
        normalized = _normalize_metric_expression(expression, aliases)
        return any(
            _contains_field(projected, field, aliases)
            and normalized == _normalize_metric_expression(projected, aliases)
            for projected in selected.values()
        )
    # 情形三：按列名或 SELECT 别名排序。
    if isinstance(expression, exp.Column):
        direct_match = (
            _resolve_column(expression, aliases) == field
            or ("." not in field and _key(expression.name) == field)
            or (
                "." in field
                and field.split(".", 1)[0] in aliases.values()
                and _key(expression.name) == field.rsplit(".", 1)[-1]
            )
        )
        if direct_match:
            return True
        return _key(expression.name) in selected and _contains_field(selected[_key(expression.name)], field, aliases)
    # 情形四：ORDER BY 1 这类按输出列序号的排序。
    if isinstance(expression, exp.Literal) and expression.is_int:
        index = int(expression.this) - 1
        return 0 <= index < len(selected) and _contains_field(list(selected.values())[index], field, aliases)
    if isinstance(expression, exp.Column) and _key(expression.name) in selected:
        return _contains_field(selected[_key(expression.name)], field, aliases)
    return False


def _has_relationship(query: exp.Select, relationship: str, dialect: str) -> bool:
    """检查 SQL 的 JOIN 条件是否符合目录登记的表关系（如 orders.customer_id = customers.id）。"""
    try:
        expected = sqlglot.parse_one(relationship, read=dialect)
    except ParseError:
        return False
    # 目录里的关系必须恰好是两个列的等式。
    expected_columns = list(expected.find_all(exp.Column))
    if len(expected_columns) != 2:
        return False
    expected_pair = {_field_key(f"{column.table}.{column.name}") for column in expected_columns}
    # 收集 FROM 和 JOIN 里的表，要求关系涉及的两张表都真实出现。
    direct_aliases: dict[str, str] = {}
    from_clause = query.args.get("from")
    sources = ([from_clause.this] if from_clause is not None else []) + [
        join.this for join in query.args.get("joins") or []
    ]
    for source in sources:
        if isinstance(source, exp.Table):
            direct_aliases[source.name.casefold()] = source.name.casefold()
            direct_aliases[source.alias_or_name.casefold()] = source.name.casefold()
    expected_tables = {column.table.casefold() for column in expected_columns}
    if not expected_tables.issubset(set(direct_aliases.values())):
        return False
    # 在每个 JOIN 的 ON 条件里找等式；列对相等（不区分左右顺序）即通过。
    for join in query.args.get("joins") or []:
        if not isinstance(join.this, exp.Table):
            continue
        condition = join.args.get("on")
        if condition is None:
            continue
        for equality in condition.find_all(exp.EQ):
            actual_pair = {
                _resolve_column(column, direct_aliases) for column in equality.find_all(exp.Column)
            }
            if actual_pair == expected_pair:
                return True
    return False


def _literal_int(expression: exp.Expression) -> int | None:
    """从整数字面量节点取出 int 值；不是整数字面量时返回 None。"""
    if not isinstance(expression, exp.Literal) or not expression.is_int:
        return None
    try:
        return int(expression.this)
    except ValueError:
        return None
