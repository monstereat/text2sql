from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from sqlalchemy import DateTime, Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


class QueryRecord(Base):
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
    url = get_settings().query_history_url
    if url.startswith("sqlite:") and url not in {"sqlite://", "sqlite:///:memory:"}:
        Path(url.removeprefix("sqlite:///").split("?", 1)[0]).parent.mkdir(
            parents=True, exist_ok=True
        )
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False} if url.startswith("sqlite:") else {},
    )
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


def record_query(
    question: str,
    sql: str,
    success: bool,
    row_count: int = 0,
    duration_ms: int = 0,
    error: str | None = None,
) -> None:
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
