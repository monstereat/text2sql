"""Prompt version registry.

Prompt text remains next to the domain parsing logic, but every model call must
reference one of these versions. The runtime config endpoint exposes metadata
only, never the full prompt body.
"""

from __future__ import annotations

PLANNER_PROMPT_VERSION = "text2sql.planner.v2"
FILTER_FIELDS_PROMPT_VERSION = "text2sql.filter_fields.v1"
FILTER_VALUES_PROMPT_VERSION = "text2sql.filter_values.v1"
INSIGHT_PROMPT_VERSION = "text2sql.insight.v1"
INSIGHT_REVIEW_PROMPT_VERSION = "text2sql.insight_review.v1"

_PROMPTS = {
    "planner": {
        "version": PLANNER_PROMPT_VERSION,
        "operation": "text2sql.plan",
        "output": "PlannerOutput",
    },
    "filter_fields": {
        "version": FILTER_FIELDS_PROMPT_VERSION,
        "operation": "text2sql.saved_view_filter_fields",
        "output": "FilterFieldsOutput",
    },
    "filter_values": {
        "version": FILTER_VALUES_PROMPT_VERSION,
        "operation": "text2sql.saved_view_filter_values",
        "output": "FilterValuesOutput",
    },
    "insight": {
        "version": INSIGHT_PROMPT_VERSION,
        "operation": "text2sql.insight",
        "output": "BusinessInsights",
    },
    "insight_review": {
        "version": INSIGHT_REVIEW_PROMPT_VERSION,
        "operation": "text2sql.insight_review",
        "output": "InsightReviewOutput",
    },
}


def describe_prompts() -> list[dict[str, str]]:
    """Return secret-free prompt/version metadata for control-plane inspection."""

    return [{"name": name, **metadata} for name, metadata in _PROMPTS.items()]
