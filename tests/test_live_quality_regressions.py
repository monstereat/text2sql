import asyncio
import json
from types import SimpleNamespace

import pytest

from app.domain.schemas import BusinessQuerySpec
from app.domain.semantic_validation import validate_sql_semantics
from app.harness.contracts import ModelCallResult
from app.workflows.text2sql import context as model_context
from app.workflows.text2sql import planner as text2sql

SCHEMA = [{
    "name": "entries",
    "columns": [
        {"name": "id", "type": "INTEGER", "nullable": False, "primary_key": True},
        {"name": "category", "type": "TEXT"},
        {"name": "created_at", "type": "TEXT"},
    ],
    "relationships": [],
}]
CATALOG = {"metrics": [{
    "name": "record_count", "expression": "COUNT(entries.id)"
}]}


@pytest.mark.parametrize("order", ["COUNT(e.id)", "record_count"])
def test_aggregate_sort_expression_and_alias_satisfy_the_same_metric(order):
    sql = (
        "SELECT e.category, COUNT(e.id) AS record_count FROM entries e "
        f"GROUP BY e.category ORDER BY {order} DESC"
    )
    spec = BusinessQuerySpec.model_validate({
        "metrics": ["record_count"], "dimensions": ["entries.category"],
        "order_by": [{"field": "record_count", "direction": "desc"}],
    })
    assert all(check.passed for check in validate_sql_semantics(sql, spec, "sqlite", SCHEMA, CATALOG))


@pytest.mark.parametrize("order", ["e.id DESC", "SUM(e.id) DESC", "COUNT(DISTINCT e.category) DESC", "COUNT(e.id) ASC"])
def test_aggregate_sort_does_not_accept_another_expression_or_direction(order):
    sql = (
        "SELECT e.category, COUNT(e.id) AS record_count FROM entries e "
        f"GROUP BY e.category ORDER BY {order}"
    )
    spec = BusinessQuerySpec.model_validate({
        "metrics": ["record_count"], "dimensions": ["entries.category"],
        "order_by": [{"field": "record_count", "direction": "desc"}],
    })
    checks = validate_sql_semantics(sql, spec, "sqlite", SCHEMA, CATALOG)
    assert any(check.name == "order:record_count" and not check.passed for check in checks)


@pytest.mark.parametrize("order", ["DATE(e.created_at) ASC", "day ASC"])
def test_date_sort_expression_matches_the_selected_time_grain(order):
    sql = (
        "SELECT DATE(e.created_at) AS day, COUNT(e.id) AS record_count FROM entries e "
        f"GROUP BY DATE(e.created_at) ORDER BY {order}"
    )
    spec = BusinessQuerySpec.model_validate({
        "metrics": ["record_count"], "dimensions": ["entries.created_at"],
        "order_by": [{"field": "entries.created_at", "direction": "asc"}],
    })
    assert all(check.passed for check in validate_sql_semantics(sql, spec, "sqlite", SCHEMA, CATALOG))


@pytest.mark.parametrize("order", ["DATE(e.created_at, '+1 day') ASC", "DATE(e.category) ASC", "DATE(e.created_at) DESC"])
def test_date_sort_does_not_accept_a_different_field_transform_or_direction(order):
    sql = (
        "SELECT DATE(e.created_at) AS day, COUNT(e.id) AS record_count FROM entries e "
        f"GROUP BY DATE(e.created_at) ORDER BY {order}"
    )
    spec = BusinessQuerySpec.model_validate({
        "metrics": ["record_count"], "dimensions": ["entries.created_at"],
        "order_by": [{"field": "entries.created_at", "direction": "asc"}],
    })
    checks = validate_sql_semantics(sql, spec, "sqlite", SCHEMA, CATALOG)
    assert any(check.name == "order:entries.created_at" and not check.passed for check in checks)


@pytest.mark.parametrize("raw", [
    {"field": "entries.category", "operator": "<>", "value": "archived"},
    "entries.category <> 'archived'",
])
def test_standard_sql_not_equal_operator_is_normalized_without_changing_the_value(raw):
    spec = BusinessQuerySpec.model_validate({"filters": [raw]})
    assert spec.filters[0].model_dump() == {
        "field": "entries.category", "operator": "!=", "value": "archived",
    }


def test_generation_request_exposes_real_schema_constraints_without_gold_answers(monkeypatch):
    request = {}
    content = json.dumps({
        "action": "execute", "sql": "SELECT COUNT(id) AS record_count FROM entries",
        "query_spec": {"metrics": ["record_count"]},
    })

    class Gateway:
        async def ainvoke_text(self, messages, *, prompt_version, operation, extra_metadata=None):
            request["messages"] = messages
            return ModelCallResult(
                content=content,
                model="test",
                prompt_version=prompt_version,
                latency_ms=1,
            )

    monkeypatch.setattr(text2sql, "get_settings", lambda: SimpleNamespace(
        llm_api_key="test-key", llm_base_url="https://example.invalid", llm_model="test",
    ))
    monkeypatch.setattr(model_context, "get_model_gateway", lambda: Gateway())
    plan = asyncio.run(text2sql.generate_plan("记录总数", SCHEMA, "sqlite"))
    assert plan.action == "execute"
    system = request["messages"][0].content
    contract = json.loads(system.split("Every query_spec must conform to this JSON schema: ")[1].split("\n\nContext trust policy:")[0])
    assert contract == BusinessQuerySpec.model_json_schema()
    assert "PRIMARY KEY" in request["messages"][-1].content
    assert "expected_rows" not in json.dumps([message.content for message in request["messages"]])
    assert "proxy metric" in system and "context is absent, clarify" in system
