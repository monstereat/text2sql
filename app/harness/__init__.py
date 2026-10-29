"""Agent Harness building blocks for guarded Text2SQL execution.

The package separates model access, context assembly, tool execution, and
observability from the deterministic FastAPI workflow. The model proposes a
query plan; only these components can turn it into a validated read-only tool
call.
"""

from app.harness.contracts import (
    ContextKind,
    ContextSource,
    ModelCallResult,
    ToolExecutionState,
    TrustLevel,
)

__all__ = [
    "ContextKind",
    "ContextSource",
    "ModelCallResult",
    "ToolExecutionState",
    "TrustLevel",
]
