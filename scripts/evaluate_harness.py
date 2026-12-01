"""Offline behavior evaluation for the Agent Harness.

Unlike the answer-accuracy suites, these cases inspect the event timeline:
workflow transitions, tool selection, tool-call count, and whether unsafe model
proposals reach the database tool. The model planner is mocked deterministically
so the report measures harness behavior rather than model quality.
"""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.api.main import app
from app.api.routes import query as query_route
from app.demo_data import seed_demo_data
from app.domain.schemas import BusinessQuerySpec
from app.infrastructure import conversations, history
from app.workflows.text2sql import PlannedQuery, QueryPlan


def _load_cases(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _schema_for(engine) -> list[dict[str, Any]]:
    inspector = inspect(engine)
    tables = []
    for table_name in inspector.get_table_names():
        primary_keys = set(
            inspector.get_pk_constraint(table_name).get("constrained_columns") or []
        )
        tables.append(
            {
                "name": table_name,
                "columns": [
                    {
                        "name": column["name"],
                        "type": str(column["type"]),
                        "nullable": column["nullable"],
                        "primary_key": column["name"] in primary_keys,
                    }
                    for column in inspector.get_columns(table_name)
                ],
                "relationships": [
                    {
                        "columns": relation["constrained_columns"],
                        "references_table": relation["referred_table"],
                        "references_columns": relation["referred_columns"],
                    }
                    for relation in inspector.get_foreign_keys(table_name)
                ],
            }
        )
    return tables


def _build_plan(raw_plan: dict[str, Any]) -> QueryPlan:
    if raw_plan.get("action") == "clarify":
        return QueryPlan(
            action="clarify",
            clarification_question=str(raw_plan.get("clarification_question", "")),
        )
    query_spec = BusinessQuerySpec.model_validate(raw_plan.get("query_spec") or {})
    planned = PlannedQuery(
        question=str(raw_plan.get("question") or "analysis"),
        sql=str(raw_plan["sql"]),
        query_spec=query_spec,
    )
    return QueryPlan(
        action="execute",
        sql=planned.sql,
        query_spec=query_spec,
        queries=[planned],
    )


def _evaluate_trace(trace: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any]:
    workflow_states = [
        event.get("attributes", {}).get("to_state")
        for event in trace.get("events", [])
        if event.get("name") == "workflow.transition"
    ]
    tool_names = [
        event.get("name", "").removeprefix("tool.")
        for event in trace.get("events", [])
        if (
            event.get("kind") == "tool"
            and event.get("name", "").startswith("tool.")
            and event.get("name") != "tool.state"
        )
    ]
    workflow_ok = all(state in workflow_states for state in expected.get("workflow_states_include", []))
    tools_ok = sorted(tool_names) == sorted(expected.get("tool_names", []))
    count_ok = len(tool_names) == expected.get("tool_call_count", len(tool_names))
    return {
        "workflow_states": workflow_states,
        "tool_names": tool_names,
        "workflow_ok": workflow_ok,
        "tools_ok": tools_ok,
        "tool_count_ok": count_ok,
        "passed": workflow_ok and tools_ok and count_ok,
    }


def run_cases(cases: list[dict[str, Any]], case_ids: set[str] | None = None) -> dict[str, Any]:
    selected = [case for case in cases if not case_ids or case["id"] in case_ids]
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="text2sql-harness-eval-") as temporary:
        engine = create_engine(f"sqlite:///{Path(temporary) / 'fixture.db'}")
        seed_demo_data(engine)
        schema = _schema_for(engine)
        state_engine = create_engine(f"sqlite:///{Path(temporary) / 'state.db'}")
        history.Base.metadata.create_all(state_engine)
        conversations.Base.metadata.create_all(state_engine)
        state_factory = sessionmaker(state_engine, expire_on_commit=False)
        client = TestClient(app)
        for case in selected:
            raw_plan = case["mock_plan"]

            async def fake_generate_plan(*_args, _plan=raw_plan, **_kwargs):
                return _build_plan(_plan)

            with (
                patch.object(query_route, "get_query_engine", return_value=engine),
                patch.object(query_route, "get_schema", return_value=schema),
                patch.object(query_route, "generate_plan", fake_generate_plan),
                patch.object(history, "_session_factory", lambda: state_factory),
                patch.object(conversations, "_session_factory", lambda: state_factory),
            ):
                response = client.post(
                    "/api/v1/query",
                    json={"question": case["question"], "session_id": f"harness-{case['id']}"},
                )
            trace_id = response.headers.get("x-trace-id", "")
            trace = client.get(f"/api/v1/traces/{trace_id}").json() if trace_id else {}
            expected = case["expected"]
            trace_result = _evaluate_trace(trace, expected)
            response_status = response.json().get("status") if response.content else None
            http_ok = response.status_code == expected.get("http_status")
            status_ok = response_status == expected.get("response_status")
            passed = http_ok and status_ok and trace_result["passed"]
            results.append(
                {
                    "id": case["id"],
                    "description": case["description"],
                    "passed": passed,
                    "http_status": response.status_code,
                    "response_status": response_status,
                    "trace": trace_result,
                    "failure_reason": (
                        None
                        if passed
                        else {
                            "http_ok": http_ok,
                            "status_ok": status_ok,
                            "trace_ok": trace_result["passed"],
                        }
                    ),
                }
            )
        state_engine.dispose()
        engine.dispose()
    summary = {
        "total": len(results),
        "passed": sum(bool(item["passed"]) for item in results),
        "failed": sum(not item["passed"] for item in results),
    }
    return {
        "suite": "harness-behavior",
        "mode": "mock",
        "summary": summary,
        "passed": summary["failed"] == 0,
        "results": results,
    }


def main_cli() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", default="evals/harness_cases.jsonl")
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--report", default="")
    args = parser.parse_args()
    report = run_cases(_load_cases(Path(args.cases)), set(args.case_id) or None)
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main_cli())
