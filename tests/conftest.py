import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.infrastructure import conversations, history


@pytest.fixture(autouse=True)
def isolate_test_history(monkeypatch):
    """API tests must never append to the developer's persisted history."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    history.Base.metadata.create_all(engine)
    conversations.Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(history, "_session_factory", lambda: factory)
    monkeypatch.setattr(conversations, "_session_factory", lambda: factory)
    try:
        yield
    finally:
        engine.dispose()
