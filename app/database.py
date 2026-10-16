# 数据库基础层：管理业务库连接，并从真实数据库读取 Schema（表结构）。
# Schema 告诉模型哪些表、字段和关联实际存在，避免凭空生成字段。
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import monotonic

from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Engine

from app.config import get_settings

_schema_cache: list[dict] | None = None
_schema_cache_refreshed_at: float | None = None
# 每 5 分钟最多自动检查一次表结构，避免每个请求都访问数据库元数据。
_SCHEMA_CACHE_TTL_SECONDS = 300
_schema_cache_lock = Lock()


def _prepare_sqlite_path(url: str) -> None:
    """SQLite 文件库连接前先确保父目录存在，否则建库会因目录缺失而失败。"""
    if not url.startswith("sqlite:") or url in {"sqlite://", "sqlite:///:memory:"}:
        return
    database_path = url.removeprefix("sqlite:///").split("?", 1)[0]
    Path(database_path).parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_query_engine() -> Engine:
    """连接配置指定的数据库，并把 SQLite 连接设为只读。"""
    # lru_cache 复用 Engine（连接池管理对象），不是缓存查询结果。
    url = get_settings().database_url
    _prepare_sqlite_path(url)
    # check_same_thread=False 允许多线程共用 SQLite 连接，适配 FastAPI 的线程模型。
    # pool_pre_ping 让连接池在取用前先探活，避免闲置连接被断开后查询报错。
    connect_args = {"check_same_thread": False} if url.startswith("sqlite:") else {}
    engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True)
    # event.listens_for 是连接事件钩子：每建立一条新连接就执行一次下面的回调。
    if url.startswith("sqlite:"):
        from sqlalchemy import event

        @event.listens_for(engine, "connect")
        def set_sqlite_read_only(dbapi_connection, _connection_record) -> None:
            # 每个新建的 SQLite 连接都启用只读限制，作为 SQL 校验之外的保护。
            # cd：query_only: 只读
            dbapi_connection.execute("PRAGMA query_only = ON")

    return engine


def _read_schema() -> list[dict]:
    """直接从数据库读取表、字段和表间关联。"""
    # inspect() 生成一个 Inspector（结构检查器）。传入 Engine 后，
    # 它读的是数据库的"元数据"（表结构信息），不是表里的业务数据。
    inspector = inspect(get_query_engine())
    # SQLAlchemy 的 inspector 从数据库获取元信息，不是读取写死的字段列表。
    tables = []  # 最终结果：每张表对应一个 dict
    # 第一步：先列出库里所有表名，再逐张表收集细节
    for table_name in inspector.get_table_names():
        # 第二步：这张表所有列的明细（列名、类型、可否为 NULL）
        columns = inspector.get_columns(table_name)
        # 第三步：主键由哪些列组成。get() 可能返回 None，用 or [] 兜底；
        # 转成 set 是为了下面能用 `列名 in 主键集合` 快速判断
        primary_keys = set(inspector.get_pk_constraint(table_name).get("constrained_columns") or [])
        # 主键标记帮助区分实体 ID；外键描述两张表应该用哪些字段关联。
        # 第四步：这张表的外键——本表哪些列指向别的表，是表间关联的依据
        foreign_keys = inspector.get_foreign_keys(table_name)
        # 第五步：把三类信息拼成统一格式的 dict，追加进结果
        tables.append(
            {
                "name": table_name,  # 表名
                # 列清单：把每列精简成对模型有用的 4 个字段
                "columns": [
                    {
                        "name": column["name"],  # 列名，如 order_id
                        "type": str(column["type"]),  # 列类型文本，如 INTEGER
                        "nullable": column["nullable"],  # 是否允许存空值
                        # 主键标记：这一列的名字是否在上面收集的主键集合里
                        "primary_key": column["name"] in primary_keys,
                    }
                    for column in columns
                ],
                # 关联清单：把每条外键翻译成"本表列 -> 对方表.对方列"
                "relationships": [
                    {
                        "columns": foreign_key["constrained_columns"],  # 本表的关联列
                        "references_table": foreign_key["referred_table"],  # 指向哪张表
                        "references_columns": foreign_key["referred_columns"],  # 指向对方哪些列
                    }
                    for foreign_key in foreign_keys
                ],
            }
        )
    # 全部表收集完毕，返回统一结构的清单
    return tables


def get_schema() -> list[dict]:
    """返回 Schema 缓存；首次调用或缓存过期时重新读取数据库。"""
    global _schema_cache, _schema_cache_refreshed_at
    with _schema_cache_lock:
        cache_expired = (
            _schema_cache_refreshed_at is None
            or monotonic() - _schema_cache_refreshed_at >= _SCHEMA_CACHE_TTL_SECONDS
        )
        if _schema_cache is None or cache_expired:
            _schema_cache = _read_schema()
            # 用单调时钟计算 TTL，不受系统时间被手动调整的影响。
            _schema_cache_refreshed_at = monotonic()
        return deepcopy(_schema_cache)


def refresh_schema() -> list[dict]:
    """重新读取数据库 Schema 并替换缓存。"""
    global _schema_cache, _schema_cache_refreshed_at
    with _schema_cache_lock:
        _schema_cache = _read_schema()
        _schema_cache_refreshed_at = monotonic()
        return deepcopy(_schema_cache)
