"""Preserve actionable expected errors as MCP errors instead of generic internal failures."""
from functools import wraps
from mcp.server.mcpserver.exceptions import ToolError


def public_tool(server):
    def register(function):
        @wraps(function)
        def guarded(*args, **kwargs):
            try:
                return function(*args, **kwargs)
            except (ValueError, OSError, RuntimeError, KeyError) as error:
                code = getattr(error, "code", type(error).__name__)
                raise ToolError(f"{code}: {error}") from error
        return server.tool(structured_output=True)(guarded)
    return register
