"""Match structured filters against parsed SQL predicates."""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from app.domain.schemas import QueryFilter
from app.domain.semantic_ast import (
    _field_matches_column,
    _literal_value,
)

_OPERATORS: dict[str, type[exp.Expression]] = {"=": exp.EQ, "!=": exp.NEQ, ">": exp.GT, ">=": exp.GTE, "<": exp.LT, "<=": exp.LTE}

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
