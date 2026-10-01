"""Deterministic checks that compare planned business intent with generated SQL."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from app.schemas import BusinessQuerySpec, QueryFilter, SemanticCheck


def infer_time_range_field(sql: str, dialect: str, schema: list[dict[str, Any]]) -> str | None:
    """Infer a missing time field only when SQL has one unambiguous date predicate."""
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except ParseError:
        return None
    where = query.args.get("where")
    if not where:
        return None
    aliases = _table_aliases(query)
    candidates: set[str] = set()
    comparison_types = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
    for comparison in where.find_all(*comparison_types):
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
            for column in ([side] if isinstance(side, exp.Column) else list(side.find_all(exp.Column))):
                candidates.add(_resolve_column(column, aliases))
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
    return next(iter(valid)) if len(valid) == 1 else None


def _is_inclusive_single_day(time_range: Any) -> bool:
    if not time_range.start or not time_range.end or not time_range.end_inclusive:
        return False
    try:
        start = date.fromisoformat(time_range.start)
        end = date.fromisoformat(time_range.end)
    except ValueError:
        return False
    return start == end and start.isoformat() == time_range.start and end.isoformat() == time_range.end


def validate_sql_semantics(
    sql: str,
    spec: BusinessQuerySpec,
    dialect: str,
    schema: list[dict[str, Any]],
    catalog: dict[str, Any],
) -> list[SemanticCheck]:
    """Check metric, dimension, filter, time, sort, and relationship requirements."""
    try:
        query = sqlglot.parse_one(sql, read=dialect)
    except ParseError:
        return [SemanticCheck(name="sql_parse", passed=False, detail="SQL 无法解析。")]
    if not isinstance(query, exp.Select):
        return [SemanticCheck(name="query_type", passed=False, detail="只支持 SELECT 查询。")]

    aliases = _table_aliases(query)
    selected = _select_expressions(query)
    checks: list[SemanticCheck] = []
    semantic_metrics = catalog.get("semantic", {}).get("metrics", [])
    registry_metrics = catalog.get("registry", {}).get("metrics", [])
    metrics = _merge_metrics(semantic_metrics, registry_metrics)
    metric_lookup = _metric_lookup(metrics)
    required_tables: set[str] = set()

    for requested in spec.metrics:
        metric = metric_lookup.get(_key(requested))
        if metric is None:
            checks.append(SemanticCheck(name=f"metric:{requested}", passed=False, detail=f"指标 {requested} 不在语义目录中。"))
            continue
        metric_name = str(metric.get("name", requested))
        alias_expr = selected.get(_key(metric_name))
        if alias_expr is None or not _matches_metric_expression(
            alias_expr, str(metric.get("expression", "")), dialect, aliases, schema, query
        ):
            checks.append(SemanticCheck(name=f"metric:{metric_name}", passed=False, detail=f"SQL 未按目录定义输出指标 {metric_name}。"))
        else:
            checks.append(SemanticCheck(name=f"metric:{metric_name}", passed=True, detail=f"SQL 指标表达式与 {metric_name} 的目录口径一致。"))
        required_tables.update(str(table).lower() for table in metric.get("tables", []) if table)
        required_tables.update(_tables_in_expression(str(metric.get("expression", "")), dialect))
        required_filter = metric.get("filters")
        if required_filter:
            passed = _has_filter(query, str(required_filter), dialect, aliases, include_joins=True)
            checks.append(SemanticCheck(
                name=f"metric_filter:{metric_name}",
                passed=passed,
                detail="指标必需筛选条件已应用。" if passed else f"SQL 缺少指标 {metric_name} 的必需筛选条件：{required_filter}。",
            ))

    for dimension in spec.dimensions:
        required = _field_key(dimension)
        present_in_select = any(_contains_field(expression, required, aliases) for expression in selected.values())
        group = query.args.get("group")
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

    for item in spec.filters:
        passed = _has_filter(query, item, dialect, aliases)
        checks.append(SemanticCheck(
            name=f"filter:{item.field}",
            passed=passed,
            detail="问题要求的筛选条件已应用。" if passed else f"SQL 缺少筛选条件 {item.field} {item.operator} {item.value!r}。",
        ))
        if "." in item.field:
            required_tables.add(item.field.split(".", 1)[0].lower())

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

    if spec.limit is not None:
        limit = query.args.get("limit")
        passed = bool(limit and _literal_int(limit.expression) is not None and _literal_int(limit.expression) <= spec.limit)
        checks.append(SemanticCheck(
            name="limit",
            passed=passed,
            detail="查询行数限制不超过用户要求。" if passed else f"SQL 未满足最多返回 {spec.limit} 行的要求。",
        ))

    if required_tables:
        actual_tables = set(aliases.values())
        present = required_tables.issubset(actual_tables)
        checks.append(SemanticCheck(
            name="required_tables",
            passed=present,
            detail="指标和维度所需的数据表均已引用。" if present else f"SQL 缺少所需表：{', '.join(sorted(required_tables - actual_tables))}。",
        ))
        for relation in catalog.get("semantic", {}).get("relationships", []):
            source = str(relation.get("from", "")).lower()
            target = str(relation.get("to", "")).lower()
            if source in required_tables and target in required_tables:
                passed = _has_relationship(query, relation.get("join", ""), dialect)
                checks.append(SemanticCheck(
                    name=f"relationship:{source}:{target}",
                    passed=passed,
                    detail="关联条件符合业务关系目录。" if passed else f"SQL 未按目录中的关系连接 {source} 和 {target}。",
                ))
    return checks or [SemanticCheck(name="semantic_spec", passed=True, detail="问题未指定可验证的语义约束。")]


def validate_result_shape(
    spec: BusinessQuerySpec, columns: list[str], sql: str | None = None, dialect: str = "sqlite"
) -> list[SemanticCheck]:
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


def _merge_metrics(*collections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for collection in collections:
        for metric in collection:
            name = str(metric.get("name", ""))
            if name:
                merged[name] = {**merged.get(name, {}), **metric}
    return list(merged.values())


def _metric_lookup(metrics: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    lookup = {}
    for metric in metrics:
        for value in (metric.get("name"), metric.get("label"), *metric.get("aliases", [])):
            if value:
                lookup[_key(str(value))] = metric
    return lookup


def _select_expressions(query: exp.Select) -> dict[str, exp.Expression]:
    expressions = {}
    for item in query.expressions:
        expression = item.this if isinstance(item, exp.Alias) else item
        alias = item.alias if isinstance(item, exp.Alias) else ""
        if alias:
            expressions[_key(alias)] = expression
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
    expected = expected.split(" where ", 1)[0]
    try:
        expected_expression = sqlglot.parse_one(expected, read=dialect)
    except ParseError:
        return False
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
    if (
        isinstance(actual_aggregate, exp.Count)
        and isinstance(actual_aggregate.this, exp.Star)
        and not isinstance(expected_argument, exp.Distinct)
        and not isinstance(expected_argument, exp.Star)
        and _metric_count_column_is_non_nullable(expected_argument, schema, aliases, query)
    ):
        actual_aggregate.set("this", expected_argument.copy())
    return _normalize_metric_expression(actual_expression, aliases) == _normalize_metric_expression(
        expected_expression, {}
    )


def _metric_count_column_is_non_nullable(
    argument: exp.Expression,
    schema: list[dict[str, Any]],
    aliases: dict[str, str],
    query: exp.Select,
) -> bool:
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
    try:
        parsed = sqlglot.parse_one(expression, read=dialect)
    except ParseError:
        return set()
    return {column.table.lower() for column in parsed.find_all(exp.Column) if column.table}


def _table_aliases(query: exp.Select) -> dict[str, str]:
    aliases = {}
    for table in query.find_all(exp.Table):
        name = table.name.lower()
        aliases[name] = name
        aliases[table.alias_or_name.lower()] = name
    return aliases


def _field_key(field: str) -> str:
    return ".".join(_key(part) for part in field.split(".", 1))


def _key(value: str) -> str:
    return value.strip().strip('"`[]').casefold()


def _resolve_column(column: exp.Column, aliases: dict[str, str]) -> str:
    table = aliases.get(column.table.lower(), column.table.lower()) if column.table else ""
    return f"{table}.{_key(column.name)}" if table else _key(column.name)


def _field_matches_column(column: exp.Column, expected: str, aliases: dict[str, str]) -> bool:
    normalized = _field_key(expected)
    if _resolve_column(column, aliases) == normalized:
        return True
    if "." not in normalized:
        return _key(column.name) == normalized
    expected_table, expected_column = normalized.split(".", 1)
    used_tables = set(aliases.values())
    return (
        not column.table
        and used_tables == {expected_table}
        and _key(column.name) == expected_column
    )


def _contains_field(expression: exp.Expression, required: str, aliases: dict[str, str]) -> bool:
    return any(_field_matches_column(column, required, aliases) for column in expression.find_all(exp.Column))


def _literal_value(expression: exp.Expression) -> Any:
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
    if isinstance(expression, (exp.Where, exp.Having)):
        return _required_filter_specs(expression.this)
    if isinstance(expression, exp.And):
        left = _required_filter_specs(expression.this)
        right = _required_filter_specs(expression.expression)
        return [*left, *right] if left and right else None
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
    if isinstance(predicate, (exp.Where, exp.Having)):
        return _predicate_implies_filter(predicate.this, requested, aliases, allow_date_equality)
    if isinstance(predicate, exp.And):
        return _predicate_implies_filter(
            predicate.this, requested, aliases, allow_date_equality
        ) or _predicate_implies_filter(
            predicate.expression, requested, aliases, allow_date_equality
        )
    if isinstance(predicate, exp.Or):
        return all(
            _predicate_implies_filter(branch, requested, aliases, allow_date_equality)
            for branch in (predicate.this, predicate.expression)
        )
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
    expression = order_item.this if isinstance(order_item, exp.Ordered) else order_item
    actual_direction = "desc" if isinstance(order_item, exp.Ordered) and order_item.args.get("desc") else "asc"
    if actual_direction != direction.lower():
        return False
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
    if isinstance(expression, exp.Literal) and expression.is_int:
        index = int(expression.this) - 1
        return 0 <= index < len(selected) and _contains_field(list(selected.values())[index], field, aliases)
    if isinstance(expression, exp.Column) and _key(expression.name) in selected:
        return _contains_field(selected[_key(expression.name)], field, aliases)
    return False


def _has_relationship(query: exp.Select, relationship: str, dialect: str) -> bool:
    try:
        expected = sqlglot.parse_one(relationship, read=dialect)
    except ParseError:
        return False
    expected_columns = list(expected.find_all(exp.Column))
    if len(expected_columns) != 2:
        return False
    expected_pair = {_field_key(f"{column.table}.{column.name}") for column in expected_columns}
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
    if not isinstance(expression, exp.Literal) or not expression.is_int:
        return None
    try:
        return int(expression.this)
    except ValueError:
        return None
