from app.infrastructure import conversations, history


def test_api_history_stores_use_an_isolated_in_memory_database():
    assert history._session_factory().kw["bind"].url.database is None
    assert conversations._session_factory().kw["bind"].url.database is None
    assert history.get_history(10) == []
    assert conversations.get_context("isolation-check") == []

    history.record_query("isolation question", "SELECT 1", True, row_count=1)
    conversations.record_turn("isolation-check", "user", "isolation question")

    assert [item["question"] for item in history.get_history(10)] == ["isolation question"]
    assert conversations.get_context("isolation-check") == [
        {"role": "user", "content": "isolation question"}
    ]
