"""Shared SQL AST helpers for semantic comparison."""

from __future__ import annotations

from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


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
