from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.api import main
from app.infrastructure import database


def test_schema_is_cached_until_manually_refreshed(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'schema-cache.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE first_table (id INTEGER PRIMARY KEY)"))

    monkeypatch.setattr(database, "get_query_engine", lambda: engine)
    monkeypatch.setattr(database, "_schema_cache", None)
    monkeypatch.setattr(database, "_schema_cache_refreshed_at", None)

    initial = database.get_schema()
    assert [table["name"] for table in initial] == ["first_table"]

    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE second_table (id INTEGER PRIMARY KEY)"))

    assert [table["name"] for table in database.get_schema()] == ["first_table"]

    refreshed = database.refresh_schema()
    assert {table["name"] for table in refreshed} == {"first_table", "second_table"}

    refreshed[0]["name"] = "mutated_copy"
    assert "mutated_copy" not in {table["name"] for table in database.get_schema()}
    engine.dispose()


def test_schema_refresh_endpoint_rescans_database(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'schema-refresh.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE before_refresh (id INTEGER PRIMARY KEY)"))

    monkeypatch.setattr(database, "get_query_engine", lambda: engine)
    monkeypatch.setattr(database, "_schema_cache", None)
    monkeypatch.setattr(database, "_schema_cache_refreshed_at", None)

    client = TestClient(main.app)
    assert [table["name"] for table in client.get("/api/v1/schema").json()["tables"]] == [
        "before_refresh"
    ]

    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE after_refresh (id INTEGER PRIMARY KEY)"))

    response = client.post("/api/v1/schema/refresh")

    assert response.status_code == 200
    assert {table["name"] for table in response.json()["tables"]} == {
        "before_refresh",
        "after_refresh",
    }
    engine.dispose()


def test_schema_cache_refreshes_after_ttl_but_reuses_it_before_expiry(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'schema-ttl.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE first_table (id INTEGER PRIMARY KEY)"))

    clock = [100.0]
    scan_calls = []
    read_schema = database._read_schema

    def track_schema_reads():
        scan_calls.append("scan")
        return read_schema()

    monkeypatch.setattr(database, "get_query_engine", lambda: engine)
    monkeypatch.setattr(database, "_schema_cache", None)
    monkeypatch.setattr(database, "_schema_cache_refreshed_at", None)
    monkeypatch.setattr(database, "monotonic", lambda: clock[0])
    monkeypatch.setattr(database, "_read_schema", track_schema_reads)

    assert [table["name"] for table in database.get_schema()] == ["first_table"]
    assert len(scan_calls) == 1

    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE second_table (id INTEGER PRIMARY KEY)"))

    clock[0] += database._SCHEMA_CACHE_TTL_SECONDS - 1
    assert [table["name"] for table in database.get_schema()] == ["first_table"]
    assert len(scan_calls) == 1

    clock[0] += 1
    assert {table["name"] for table in database.get_schema()} == {
        "first_table",
        "second_table",
    }
    assert len(scan_calls) == 2
    engine.dispose()


def test_app_scans_schema_once_on_startup(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "refresh_schema", lambda: calls.append("scan"))

    with TestClient(main.app):
        pass

    assert calls == ["scan"]
