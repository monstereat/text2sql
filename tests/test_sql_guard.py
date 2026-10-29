import pytest

from app.domain.sql_guard import SQLValidationError, validate_select


def test_validate_select_accepts_read_query_and_preserves_limit() -> None:
    sql = "SELECT id FROM users WHERE active = 1 LIMIT 10"

    validated_sql = validate_select(sql, dialect="sqlite", max_rows=100)

    assert validated_sql == sql


def test_validate_select_appends_limit_when_missing() -> None:
    validated_sql = validate_select(
        "SELECT id FROM users",
        dialect="sqlite",
        max_rows=100,
    )

    assert validated_sql == "SELECT id FROM users LIMIT 100"


def test_validate_select_caps_limit_at_max_rows() -> None:
    validated_sql = validate_select(
        "SELECT id FROM users LIMIT 1000",
        dialect="sqlite",
        max_rows=100,
    )

    assert validated_sql == "SELECT id FROM users LIMIT 100"


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO users (id) VALUES (1)",
        "UPDATE users SET active = 0",
        "DELETE FROM users",
        "DROP TABLE users",
        "CREATE TABLE archive (id INTEGER)",
        "SELECT id INTO archive FROM users",
        "SELECT id FROM users FOR UPDATE",
    ],
)
def test_validate_select_rejects_write_or_management_statements(sql: str) -> None:
    with pytest.raises(SQLValidationError):
        validate_select(sql, dialect="sqlite", max_rows=100)


def test_validate_select_rejects_multiple_statements() -> None:
    sql = "SELECT id FROM users; SELECT id FROM admins"

    with pytest.raises(SQLValidationError, match="只允许执行一条 SQL 查询"):
        validate_select(sql, dialect="sqlite", max_rows=100)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT load_extension('/tmp/untrusted')",
        "SELECT LOAD_EXTENSION('/tmp/untrusted', 'entry_point')",
        'SELECT "load_extension"(\'/tmp/untrusted\')',
        "SELECT writefile('/tmp/file', 'content')",
        "SELECT WRITEFILE('/tmp/file', 'content')",
        'SELECT "writefile"(\'/tmp/file\', \'content\')',
        "SELECT id FROM users WHERE load_extension('/tmp/untrusted') IS NULL",
        "SELECT CASE WHEN 1 = 0 THEN writefile('/tmp/file', 'content') ELSE 1 END",
        "SELECT value FROM (SELECT load_extension('/tmp/untrusted') AS value) nested",
        (
            "WITH unsafe AS (SELECT writefile('/tmp/file', 'content') AS value) "
            "SELECT value FROM unsafe"
        ),
    ],
)
def test_validate_select_rejects_side_effect_functions_in_any_expression(sql: str) -> None:
    with pytest.raises(SQLValidationError, match="扩展加载或文件写入"):
        validate_select(sql, dialect="sqlite", max_rows=100)


def test_validate_select_does_not_block_function_names_used_as_data() -> None:
    sql = "SELECT 'load_extension' AS label, writefile AS stored_value FROM settings"
    assert validate_select(sql, dialect="sqlite", max_rows=100).endswith("LIMIT 100")
