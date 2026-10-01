from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from sqlalchemy import DateTime, Integer, String, create_engine, delete, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class ConversationTurn(Base):
    __tablename__ = "conversation_turns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(String(4000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


@lru_cache
def _session_factory():
    data_dir = Path(__file__).resolve().parent.parent / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{data_dir / 'conversations.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


def _expire_old_turns(session) -> None:
    session.execute(
        delete(ConversationTurn).where(
            ConversationTurn.created_at < datetime.now(UTC) - timedelta(days=30)
        )
    )


def record_turn(session_id: str, role: str, content: str) -> None:
    with _session_factory()() as session:
        _expire_old_turns(session)
        session.add(
            ConversationTurn(
                session_id=session_id,
                role=role,
                content=content[:4000],
                created_at=datetime.now(UTC),
            )
        )
        session.commit()


def get_context(session_id: str, limit: int = 8) -> list[dict[str, str]]:
    with _session_factory()() as session:
        _expire_old_turns(session)
        turns = session.scalars(
            select(ConversationTurn)
            .where(ConversationTurn.session_id == session_id)
            .order_by(ConversationTurn.id.desc())
            .limit(limit)
        ).all()
        return [{"role": turn.role, "content": turn.content} for turn in reversed(turns)]
