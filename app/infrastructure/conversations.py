"""多轮会话上下文：按会话保存用户与助手的每轮对话，供后续查询理解前文。"""

from datetime import UTC, datetime, timedelta
from functools import lru_cache

from sqlalchemy import DateTime, Integer, String, create_engine, delete, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from app.config import get_settings
from app.harness.storage.cache import TTLCache


# 会话记录放在独立 MySQL 状态库中，与业务只读库互不影响，因此单独定义 Base。
class Base(DeclarativeBase):
    """会话库 ORM 模型的公共基类。"""


# 一行对应对话中的一句话：session_id 区分会话，role 取 user 或 assistant。
class ConversationTurn(Base):
    """单轮对话记录，按会话分组、按时间排序。"""
    # 这个类对应 MySQL 状态库中的 conversation_turns 表。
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
    """缓存会话工厂；首次调用时连接 MySQL 状态库并创建表结构。"""
    url = get_settings().conversations_url
    engine = create_engine(url, pool_pre_ping=True, pool_recycle=3600)
    # create_all 按模型定义自动建表，表已存在则跳过。
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


_context_cache: TTLCache | None = None


def _get_context_cache() -> TTLCache:
    """Lazily create the read-through cache from runtime settings."""

    global _context_cache
    if _context_cache is None:
        settings = get_settings()
        _context_cache = TTLCache(
            max_entries=getattr(settings, "session_cache_max_entries", 1024),
            default_ttl_seconds=getattr(settings, "session_cache_ttl_seconds", 30),
        )
    return _context_cache


def _cache_key(session_id: str, limit: int, factory_id: int) -> str:
    return f"session:{session_id}:limit:{limit}:factory:{factory_id}"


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
    # MySQL/持久库 remains the source of truth. Invalidate every cached page
    # for this session so the next read is a write-through miss.
    _get_context_cache().clear_prefix(f"session:{session_id}:")


def get_context(session_id: str, limit: int = 24) -> list[dict[str, str]]:
    """返回较宽的会话窗口，由 ContextBuilder 再做预算裁剪和历史摘要。

    读取端不再只取最后 8 条，否则更早但仍有用的关键约束会永久丢失；
    真正进入模型的上下文由 ContextBuilder 按 Token 预算决定。
    """
    factory = _session_factory()
    cache = _get_context_cache()
    cache_key = _cache_key(session_id, limit, id(factory))
    cached = cache.get(cache_key)
    if isinstance(cached, list):
        return [dict(item) for item in cached]
    with factory() as session:
        _expire_old_turns(session)
        # 先按 id 倒序取最近 limit 条，再反转回时间正序，符合对话的阅读顺序。
        turns = session.scalars(
            select(ConversationTurn)
            .where(ConversationTurn.session_id == session_id)
            .order_by(ConversationTurn.id.desc())
            .limit(limit)
        ).all()
        context = [{"role": turn.role, "content": turn.content} for turn in reversed(turns)]
    cache.set(cache_key, context)
    return [dict(item) for item in context]
