"""查询历史记录：把每次问答的问题、SQL、成败与耗时写入独立的 SQLite 历史库。"""

from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from sqlalchemy import DateTime, Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from app.config import get_settings


# DeclarativeBase 是 SQLAlchemy ORM 的模型基类：继承它的类对应库里的一张表。
class Base(DeclarativeBase):
    """历史库 ORM 模型的公共基类，负责汇集所有表结构定义。"""


# 一行对应一次查询请求，字段与前端历史列表展示的条目一一对应。
class QueryRecord(Base):
    """单次查询的历史记录，存储在 query_history 表。"""
    __tablename__ = "query_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    question: Mapped[str] = mapped_column(String(2000))
    sql: Mapped[str] = mapped_column(String)
    success: Mapped[bool]
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


@lru_cache
def _session_factory():
    """创建并缓存“会话工厂”；lru_cache 让整个进程共用一个引擎与连接池。"""
    url = get_settings().query_history_url
    # SQLite 文件库先确保父目录存在，避免建库时因目录缺失而失败。
    if url.startswith("sqlite:") and url not in {"sqlite://", "sqlite:///:memory:"}:
        Path(url.removeprefix("sqlite:///").split("?", 1)[0]).parent.mkdir(
            parents=True, exist_ok=True
        )
    # check_same_thread=False 允许多线程共用 SQLite 连接，适配 FastAPI 的线程模型。
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False} if url.startswith("sqlite:") else {},
    )
    # create_all 按模型定义自动建表，表已存在则跳过，适合历史库这种简单场景。
    Base.metadata.create_all(engine)
    # sessionmaker 生成会话对象；expire_on_commit=False 让提交后的对象仍可直接读值。
    return sessionmaker(engine, expire_on_commit=False)


def record_query(
    question: str,
    sql: str,
    success: bool,
    row_count: int = 0,
    duration_ms: int = 0,
    error: str | None = None,
) -> None:
    """把一次查询的结果写入历史库；即使查询失败也能带上 error 便于排查。"""
    # session 相当于一次数据库“工作单元”，with 退出时自动释放连接。
    with _session_factory()() as session:
        session.add(
            QueryRecord(
                question=question,
                sql=sql,
                success=success,
                row_count=row_count,
                duration_ms=duration_ms,
                error=error,
                created_at=datetime.now(UTC),
            )
        )
        session.commit()


def get_history(limit: int) -> list[dict]:
    """按新到旧取最近 limit 条历史，并转成 API 可直接返回的字典列表。"""
    with _session_factory()() as session:
        records = session.scalars(
            select(QueryRecord).order_by(QueryRecord.id.desc()).limit(limit)
        ).all()
        return [
            {
                "id": record.id,
                "question": record.question,
                "sql": record.sql,
                "success": record.success,
                "row_count": record.row_count,
                "duration_ms": record.duration_ms,
                "error": record.error,
                "created_at": record.created_at,
            }
            for record in records
        ]
