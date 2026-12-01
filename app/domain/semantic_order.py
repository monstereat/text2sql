"""Match requested sort order and catalog relationships against SQL."""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from app.domain.semantic_ast import (
    _contains_field,
    _field_key,
    _key,
    _normalize_metric_expression,
    _resolve_column,
)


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
