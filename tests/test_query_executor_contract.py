from unittest.mock import MagicMock

import pytest

from app.domain.sql_guard import SQLValidationError, validate_select
from app.evaluation import _create_demo_engine
from app.infrastructure.query_executor import execute_readonly


@pytest.fixture
def engine(tmp_path):
    value = _create_demo_engine(tmp_path / "query-contract.db")
    yield value
    value.dispose()


@pytest.mark.parametrize("json_text,path,expected", [
    ('{"value":null}', '$.value', None),
    ('{"value":12}', '$.value', 12),
    ('{"value":1.25}', '$.value', 1.25),
    ('{"value":true}', '$.value', 1),
    ('{"value":false}', '$.value', 0),
    ('{"value":"hello"}', '$.value', 'hello'),
    ('{"value":{"nested":1}}', '$.value', '{"nested":1}'),
    ('{"value":[1,null]}', '$.value', '[1,null]'),
    ('{"value":12}', '$.missing', None),
])
def test_sqlite_json_extract_preserves_sql_value_and_type(engine, json_text, path, expected):
    sql = f"SELECT JSON_EXTRACT('{json_text}', '{path}') AS value"
    safe = validate_select(sql, "sqlite", 500)
    _, original, _ = execute_readonly(engine, sql, 500, 5)
    _, rewritten, _ = execute_readonly(engine, safe, 500, 5)
    assert original == rewritten == [{"value": expected}]
    assert type(rewritten[0]["value"]) is type(expected)
    assert "JSON_EXTRACT(" in safe


@pytest.mark.parametrize("operator,expected", [("->", "null"), ("->>", None)])
def test_native_json_arrows_keep_their_distinct_null_behavior(engine, operator, expected):
    sql = f"SELECT JSON_OBJECT('value', NULL) {operator} '$.value' AS value"
    safe = validate_select(sql, "sqlite", 500)
    _, result, _ = execute_readonly(engine, safe, 500, 5)
    assert result == [{"value": expected}]
    assert type(result[0]["value"]) is type(expected)


@pytest.mark.parametrize("sql,expected", [
    ("SELECT JSON_EXTRACT('{\"a\":1,\"b\":null}', '$.a', '$.b') AS value", '[1,null]'),
    ("SELECT JSON_EXTRACT(JSON_EXTRACT('{\"outer\":{\"value\":null}}', '$.outer'), '$.value') AS value", None),
])
def test_multiple_paths_and_nested_json_functions_preserve_results(engine, sql, expected):
    _, result, _ = execute_readonly(engine, validate_select(sql, "sqlite", 500), 500, 5)
    assert result == [{"value": expected}]
    assert type(result[0]["value"]) is type(expected)


def test_colon_inside_a_literal_is_not_an_unbound_parameter(engine):
    sql = "SELECT ':unbound' AS value, JSON_VALID('{\"ok\":1}') AS valid"
    _, rows, _ = execute_readonly(engine, validate_select(sql, "sqlite", 500), 500, 5)
    assert rows == [{"value": ":unbound", "valid": 1}]


def test_actual_parameters_remain_bound_and_are_never_sql_interpolated(engine):
    value = "'; DELETE FROM orders; --"
    sql = validate_select("SELECT :value AS label, JSON_EXTRACT(:payload, '$.value') AS data", "sqlite", 500)
    _, rows, _ = execute_readonly(engine, sql, 500, 5, {"value": value, "payload": '{"value":null}'})
    assert rows == [{"label": value, "data": None}]
    _, count, _ = execute_readonly(engine, "SELECT COUNT(*) AS n FROM orders", 500, 5)
    assert count == [{"n": 4}]


def test_mysql_driver_escapes_percent_literals_without_parameters():
    engine = MagicMock()
    engine.dialect.name = "mysql"
    engine.dialect.paramstyle = "format"
    connection = engine.connect.return_value.__enter__.return_value
    result = connection.exec_driver_sql.return_value
    result.keys.return_value = []
    result.fetchmany.return_value = []
    sql = "SELECT DATE_FORMAT(created_at, '%Y-%m') AS month FROM orders"

    execute_readonly(engine, sql, 10, 5)

    assert connection.exec_driver_sql.call_args_list[-1].args[0] == sql.replace("%", "%%")


def test_json_wrapping_does_not_hide_a_side_effect_function():
    with pytest.raises(SQLValidationError):
        validate_select("SELECT JSON_EXTRACT(load_extension('/tmp/untrusted'), '$.value')", "sqlite", 500)
