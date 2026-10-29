"""Deterministic schema retrieval for large databases.

The demo database is small enough to include every table. Production schemas can
contain hundreds of tables, so the planner receives a ranked, bounded subset
instead of flooding the context window. This is a lexical, auditable form of
"related context" retrieval; if the schema is already small, behavior is
unchanged and all tables are returned.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SchemaSelection:
    tables: list[dict[str, Any]]
    selected_table_names: list[str]
    omitted_table_names: list[str]
    reason: str


def _question_terms(question: str) -> set[str]:
    lowered = question.casefold()
    terms = {term for term in re.findall(r"[a-z0-9_]{2,}", lowered)}
    for run in re.findall(r"[\u4e00-\u9fff]+", lowered):
        if len(run) <= 6:
            terms.add(run)
        else:
            terms.update(run[index : index + 2] for index in range(len(run) - 1))
    return terms


def _metric_matches_question(metric: dict[str, Any], question: str, terms: set[str]) -> bool:
    values = [
        metric.get("name"),
        metric.get("label"),
        metric.get("definition"),
        *(metric.get("aliases") or []),
    ]
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        lowered = value.casefold()
        if lowered in question or lowered in terms:
            return True
    return False


def select_schema_context(
    *,
    question: str,
    schema: list[dict[str, Any]],
    catalog: dict[str, Any] | None = None,
    max_tables: int = 20,
) -> SchemaSelection:
    """Return a bounded schema subset with catalog- and relationship-awareness."""

    max_tables = max(1, int(max_tables))
    if len(schema) <= max_tables:
        names = [str(table.get("name", "")) for table in schema]
        return SchemaSelection(
            tables=list(schema),
            selected_table_names=names,
            omitted_table_names=[],
            reason="all_tables_within_budget",
        )

    question_lowered = question.casefold()
    terms = _question_terms(question)
    scores: dict[str, int] = {
        str(table.get("name", "")): 0 for table in schema if table.get("name")
    }

    # A catalog metric that matches the question makes every table referenced by
    # its expression/filters relevant. This handles Chinese aliases even when the
    # English identifiers never appear verbatim in the user question.
    catalog = catalog or {}
    for metric in catalog.get("metrics", []):
        if not isinstance(metric, dict) or not _metric_matches_question(metric, question_lowered, terms):
            continue
        metric_text = " ".join(
            str(metric.get(key) or "") for key in ("name", "label", "definition", "expression", "filters")
        ).casefold()
        for table_name in scores:
            if table_name.casefold() in metric_text:
                scores[table_name] += 10

    for table in schema:
        table_name = str(table.get("name", ""))
        if not table_name:
            continue
        if table_name.casefold() in question_lowered or table_name.casefold() in terms:
            scores[table_name] += 12
        for column in table.get("columns", []):
            column_name = str(column.get("name", ""))
            if column_name and (column_name.casefold() in question_lowered or column_name.casefold() in terms):
                scores[table_name] += 4

    ranked_names = [
        name
        for name, _score in sorted(
            scores.items(),
            key=lambda item: (-item[1], next(
                (index for index, table in enumerate(schema) if table.get("name") == item[0]),
                len(schema),
            )),
        )
    ]
    selected: list[str] = []
    if any(scores.get(name, 0) > 0 for name in ranked_names):
        selected.extend(ranked_names[:max_tables])
    else:
        # No lexical signal: preserve a deterministic bounded prefix rather than
        # returning an empty schema.
        selected.extend(
            [str(table.get("name", "")) for table in schema[:max_tables] if table.get("name")]
        )

    # Pull in directly related foreign-key tables so a selected root table keeps
    # its join paths. This does not expand transitively beyond one hop.
    table_by_name = {str(table.get("name", "")): table for table in schema}
    selected_set = set(selected)
    for table_name in list(selected):
        table = table_by_name.get(table_name, {})
        for relation in table.get("relationships", []):
            related = str(relation.get("references_table", ""))
            if related and related not in selected_set and len(selected) < max_tables:
                selected.append(related)
                selected_set.add(related)

    # If scoring produced fewer tables than the budget, keep only the relevant
    # set; unrelated tables would dilute attention.
    selected_tables = [table_by_name[name] for name in selected if name in table_by_name]
    all_names = [str(table.get("name", "")) for table in schema if table.get("name")]
    omitted = [name for name in all_names if name not in selected_set]
    return SchemaSelection(
        tables=selected_tables,
        selected_table_names=[str(table.get("name", "")) for table in selected_tables],
        omitted_table_names=omitted,
        reason="ranked_by_question_catalog_and_relationships",
    )
