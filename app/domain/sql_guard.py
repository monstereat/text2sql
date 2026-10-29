# SQL 安全门：AST 是 SQL 解析后的语法树，可以检查真正的语句/函数结构。
# SQLite 方言兼容分支仅用于跨方言安全回归与隔离评测。
# 这里检查是否允许执行；“是否答对业务问题”由 semantic_validation.py 另行检查。
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError


class SQLValidationError(Exception):
    """SQL 未通过安全检查时抛出；API 层会把它转换成对用户友好的错误提示。"""


def validate_select(sql: str, dialect: str, max_rows: int) -> str:
    """检查 SQL 是否是一条只读查询，拦截写入和危险函数，并限制返回行数。"""
    # 先校验调用方传入的行数上限本身是否合法，后面的改写逻辑依赖这个正整数。
    if not isinstance(max_rows, int) or isinstance(max_rows, bool) or max_rows < 1:
        raise SQLValidationError("最大返回行数必须是正整数。")

    try:
        # read=dialect 指定 SQLite/MySQL 等语法，parse 返回语句列表。
        statements = sqlglot.parse(sql, read=dialect)
    except (ParseError, TokenError) as exc:
        raise SQLValidationError("生成的 SQL 无法解析。") from exc

    # 注入攻击常用分号拼接第二条语句（如 "; DROP TABLE ..."），因此只放行一条语句。
    if len(statements) != 1 or statements[0] is None:
        raise SQLValidationError("只允许执行一条 SQL 查询。")

    query = statements[0]
    # AST 顶层节点必须是 Select：看似以 SELECT 开头、实为 PRAGMA 等命令的会被拦下。
    if not isinstance(query, exp.Select):
        raise SQLValidationError("只允许执行 SELECT 查询。")

    # find_all 遍历语法树中的子节点；不能只看开头 SELECT，嵌套查询也可能藏写操作。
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
    # SELECT INTO 会把结果写成新表/文件，锁定读取会干扰业务，这类副作用一并禁止。
    if any(node.args.get("into") for node in query.find_all(exp.Select)):
        raise SQLValidationError("不允许使用 SELECT INTO。")
    if query.find(exp.Into):
        raise SQLValidationError("不允许使用 SELECT INTO。")
    if query.find(exp.Lock):
        raise SQLValidationError("不允许使用锁定读取。")

    # SQLite 的 load_extension 能加载动态库、writefile 能把数据写进文件，都是严重副作用。
    # 它们在语法树里是“匿名函数”（SQLGlot 不认识其名字），因此按函数名单拦截。
    if any(
        isinstance(function, exp.Anonymous)
        and function.name.casefold() in {"load_extension", "writefile"}
        for function in query.find_all(exp.Func)
    ):
        raise SQLValidationError("不允许调用扩展加载或文件写入函数。")

    # 即使生成的 SQL 想取更多数据，也不能超过调用方设定的行数上限。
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
    # 以下是 SQLite 特有的 JSON 函数兼容改写，属于方言适配，与安全检查无关。
    if dialect == "sqlite":
        # 保留 JSON_EXTRACT 原有的数值/空值类型，不能让序列化把它改成返回 JSON 文本的 ->。
        # 原生 ->/->> 有各自的 AST 标记，不走此函数替换；从内到外处理嵌套提取。
        for extraction in reversed(list(query.find_all(exp.JSONExtract))):
            if type(extraction) is exp.JSONExtract and "only_json_types" not in extraction.args:
                extraction.replace(exp.Anonymous(
                    this="JSON_EXTRACT",
                    expressions=[extraction.this, extraction.expression, *extraction.expressions],
                ))
    # 将校验并限制行数后的语法树重新输出为 SQL，调用方执行的是这份安全版本。
    return query.sql(dialect=dialect)
