from app.harness.tool_runtime import ToolContext
from app.tools import get_tool_runtime


def execute_readonly_via_tool(engine, sql, max_rows, timeout_seconds, parameters=None):
    """Execute SQL only through the allowlisted tool and its second AST check."""
    result = get_tool_runtime().invoke(
        "execute_readonly_sql",
        {"sql": sql, "max_rows": max_rows, "timeout_seconds": timeout_seconds,
         "parameters": parameters or {}},
        context=ToolContext(engine=engine),
    )
    return result.columns, result.rows, result.truncated
