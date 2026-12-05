# 真正访问数据库的执行层。调用前仍需通过 sql_guard 与业务语义校验。
# SQLite 分支仅服务隔离测试/评测夹具；应用运行时配置拒绝 SQLite URL。
import time
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Engine, text


class UnsupportedDialectError(Exception):
    """数据库方言不在支持名单内时抛出：没适配过的方言无法保证只读与超时。"""


def execute_readonly(
    engine: Engine, sql: str, max_rows: int, timeout_seconds: int,
    parameters: dict | None = None,
) -> tuple[list[str], list[dict], bool]:
    """在只读和超时限制内执行 SQL；多读一行，用来判断结果是否被截断。"""
    # 方言白名单：三种数据库各自的只读/超时设置方式在下面都有适配，其余直接拒绝。
    if engine.dialect.name not in {"sqlite", "postgresql", "mysql"}:
        raise UnsupportedDialectError(f"暂不支持只读查询方言：{engine.dialect.name}")
    with engine.connect() as connection:
        # with 在结束或报错时归还连接；读取业务库不需要提交写入事务。
        raw_connection = None
        if engine.dialect.name == "sqlite":
            raw_connection = connection.connection.driver_connection
            # 对底层连接再设一次只读 PRAGMA：与连接层设置、sql_guard 校验构成多道防线。
            raw_connection.execute("PRAGMA query_only = ON")
            deadline = time.monotonic() + timeout_seconds
            # SQLite 每执行约 1000 条虚拟机指令检查一次；回调返回 1 会中止查询。
            # monotonic 是不会受系统校时影响的计时器，适合判断超时。
            raw_connection.set_progress_handler(
                lambda: 1 if time.monotonic() > deadline else 0, 1000
            )
        elif engine.dialect.name == "postgresql":
            # PostgreSQL 使用事务只读设置和数据库自身的语句超时。
            connection.execute(text("SET TRANSACTION READ ONLY"))
            connection.execute(
                text("SELECT set_config('statement_timeout', :timeout, true)"),
                {"timeout": f"{timeout_seconds * 1000}ms"},
            )
        elif engine.dialect.name == "mysql":
            # MySQL 使用只读事务；MAX_EXECUTION_TIME 限制 SELECT 的执行毫秒数。
            connection.exec_driver_sql("START TRANSACTION READ ONLY")
            connection.exec_driver_sql(
                f"SET SESSION MAX_EXECUTION_TIME = {int(timeout_seconds * 1000)}"
            )
        try:
            # 有 parameters 时，:参数名 是占位符，筛选值交给驱动绑定，不能拼入 SQL。
            # 没有参数时直接执行 SQL，避免 JSON 文本中的冒号被 text() 当成占位符。
            # MySQL 的 format/pyformat 驱动会再做一次百分号插值，字面量 % 需先加倍。
            result = (
                connection.execute(text(sql), parameters)
                if parameters
                else connection.exec_driver_sql(
                    sql.replace("%", "%%")
                    if engine.dialect.name == "mysql"
                    and engine.dialect.paramstyle in {"format", "pyformat"}
                    else sql
                )
            )
            columns = list(result.keys())
            # row._mapping 像字典一样按列名取值；下面把每行转换成前端能接收的字典。
            # 日期转 ISO 字符串，Decimal（金钱等精确小数）转字符串，避免 JSON 编码失败。
            rows = [
                {
                    key: value.isoformat()
                    if isinstance(value, (datetime, date))
                    else str(value)
                    if isinstance(value, Decimal)
                    else value
                    for key, value in row._mapping.items()
                }
                for row in result.fetchmany(max_rows + 1)
            ]
        finally:
            # finally 即使遇到异常也会执行，清除回调，避免影响复用此连接的下一次查询。
            if raw_connection is not None:
                raw_connection.set_progress_handler(None, 0)
    truncated = len(rows) > max_rows
    # 多读出的那一行只用于判断还有没有数据，响应仍只返回 max_rows 行。
    return columns, rows[:max_rows], truncated
