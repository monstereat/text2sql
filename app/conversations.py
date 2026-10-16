"""多轮会话上下文：按会话保存用户与助手的每轮对话，供后续查询理解前文。"""

from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from sqlalchemy import DateTime, Integer, String, create_engine, delete, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


# 会话记录放在独立的 SQLite 文件里，与业务库、历史库互不影响，因此单独定义 Base。
class Base(DeclarativeBase):
    """会话库 ORM 模型的公共基类。"""


# 一行对应对话中的一句话：session_id 区分会话，role 取 user 或 assistant。
class ConversationTurn(Base):
    """单轮对话记录，按会话分组、按时间排序。"""
    # 这个类对应数据库里的表名；建表后位于 data/conversations.db
    __tablename__ = "conversation_turns"

    # Mapped[int] 是类型标注：Python 里是 int，SQLAlchemy 据此生成 INTEGER 列；
    # primary_key=True 表示主键——自增编号，唯一标识每一行，get_context 也靠它排序
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 属于哪段对话；String(64)=最多 64 字符，index=True 建索引，按会话查历史更快
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    # 这句话是谁说的："user"=用户提问，"assistant"=助手回答
    role: Mapped[str] = mapped_column(String(16))
    # 对话内容本身；String(4000)=最多存 4000 字符，record_turn 里超长会先截断
    content: Mapped[str] = mapped_column(String(4000))
    # 记录时间；timezone=True 表示带时区，index=True 是因为清理 30 天前旧数据要按它过滤
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


@lru_cache
def _session_factory():
    """缓存会话工厂；首次调用时在 data/ 下创建会话数据库与表结构。"""
    data_dir = Path(__file__).resolve().parent.parent / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False 允许多线程共用 SQLite 连接，适配 FastAPI 的线程模型。
    engine = create_engine(
        f"sqlite:///{data_dir / 'conversations.db'}",
        connect_args={"check_same_thread": False},
    )
    # create_all 按模型定义自动建表，表已存在则跳过。
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


def _expire_old_turns(session) -> None:
    """删除 30 天前的旧对话，防止会话库随时间无限增长。"""
    session.execute(
        delete(ConversationTurn).where(
            ConversationTurn.created_at < datetime.now(UTC) - timedelta(days=30)
        )
    )


def record_turn(session_id: str, role: str, content: str) -> None:
    """保存一轮对话；内容超过 4000 字会截断，与字段长度上限保持一致。"""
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
    """按时间顺序取回最近几轮对话，让下一次查询能接着理解前文。"""
    with _session_factory()() as session:
        _expire_old_turns(session)
        # 先按 id 倒序取最近 limit 条，再反转回时间正序，符合对话的阅读顺序。
        turns = session.scalars(
            select(ConversationTurn)
            .where(ConversationTurn.session_id == session_id)
            .order_by(ConversationTurn.id.desc())
            .limit(limit)
        ).all()
        return [{"role": turn.role, "content": turn.content} for turn in reversed(turns)]
