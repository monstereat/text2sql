"""Explicit workflow state machine for the short-lived Text2SQL run.

This is intentionally not a free-form ReAct loop. The application path is
deterministic; the model only supplies a structured plan. Explicit states make
transitions observable and prevent accidental execution after a clarification
or terminal state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from app.harness.observability import trace_event


class WorkflowState(StrEnum):
    CREATED = "created"
    WAITING_MODEL = "waiting_model"
    EXECUTING_TOOL = "executing_tool"
    ANALYZING = "analyzing"
    WAITING_USER = "waiting_user"
    PARTIAL = "partial"
    COMPLETED = "completed"
    FAILED = "failed"


_ALLOWED_TRANSITIONS: dict[WorkflowState, set[WorkflowState]] = {
    WorkflowState.CREATED: {
        WorkflowState.WAITING_MODEL,
        WorkflowState.EXECUTING_TOOL,
        WorkflowState.FAILED,
    },
    WorkflowState.WAITING_MODEL: {
        WorkflowState.EXECUTING_TOOL,
        WorkflowState.WAITING_USER,
        WorkflowState.FAILED,
    },
    WorkflowState.EXECUTING_TOOL: {
        WorkflowState.EXECUTING_TOOL,
        WorkflowState.ANALYZING,
        WorkflowState.PARTIAL,
        WorkflowState.COMPLETED,
        WorkflowState.WAITING_USER,
        WorkflowState.FAILED,
    },
    WorkflowState.ANALYZING: {
        WorkflowState.PARTIAL,
        WorkflowState.COMPLETED,
        WorkflowState.FAILED,
    },
    WorkflowState.WAITING_USER: {WorkflowState.FAILED},
    WorkflowState.PARTIAL: set(),
    WorkflowState.COMPLETED: set(),
    WorkflowState.FAILED: set(),
}


class WorkflowTransitionError(ValueError):
    """Raised when application code attempts an invalid state transition."""


@dataclass
class WorkflowRun:
    """Mutable in-request state with a deterministic transition history."""

    name: str
    state: WorkflowState = WorkflowState.CREATED
    history: list[dict[str, str]] = field(default_factory=list)

    def transition(self, target: WorkflowState) -> None:
        if target == self.state:
            return
        if target not in _ALLOWED_TRANSITIONS[self.state]:
            raise WorkflowTransitionError(
                f"工作流 {self.name} 不允许从 {self.state.value} 转到 {target.value}。"
            )
        previous = self.state
        self.state = target
        self.history.append({"from": previous.value, "to": target.value})
        trace_event(
            "workflow.transition",
            kind="workflow",
            workflow=self.name,
            from_state=previous.value,
            to_state=target.value,
        )
