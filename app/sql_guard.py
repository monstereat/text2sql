import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


class SQLValidationError(Exception):
    pass


def validate_select(sql: str, dialect: str, max_rows: int) -> str:
    if not isinstance(max_rows, int) or isinstance(max_rows, bool) or max_rows < 1:
        raise SQLValidationError("最大返回行数必须是正整数。")

    try:
        statements = sqlglot.parse(sql, read=dialect)
    except ParseError as exc:
        raise SQLValidationError("生成的 SQL 无法解析。") from exc

    if len(statements) != 1 or statements[0] is None:
        raise SQLValidationError("只允许执行一条 SQL 查询。")

    query = statements[0]
    if not isinstance(query, exp.Select):
        raise SQLValidationError("只允许执行 SELECT 查询。")

    # Inspect every descendant as well as the root. CTEs and nested queries can
    # otherwise hide write statements or SELECT INTO clauses under a SELECT.
    forbidden = (
        exp.Insert,
        exp.Update,
        exp.Delete,
        exp.Drop,
        exp.Alter,
        exp.Create,
        exp.Command,
    )
    if any(query.find_all(*forbidden)):
        raise SQLValidationError("查询中包含不允许的写入或管理语句。")
    if any(node.args.get("into") for node in query.find_all(exp.Select)):
        raise SQLValidationError("不允许使用 SELECT INTO。")
    if query.find(exp.Into):
        raise SQLValidationError("不允许使用 SELECT INTO。")
    if query.find(exp.Lock):
        raise SQLValidationError("不允许使用锁定读取。")

    current_limit = query.args.get("limit")
    if current_limit is None:
        query = query.limit(max_rows)
    else:
        limit_expression = current_limit.expression
        try:
            if not isinstance(limit_expression, exp.Literal) or not limit_expression.is_number:
                raise ValueError
            requested_limit = int(limit_expression.this)
        except (AttributeError, TypeError, ValueError):
            raise SQLValidationError("LIMIT 必须是整数。") from None
        if requested_limit < 1:
            raise SQLValidationError("LIMIT 必须大于 0。")
        if requested_limit > max_rows:
            query = query.limit(max_rows)
    return query.sql(dialect=dialect)
