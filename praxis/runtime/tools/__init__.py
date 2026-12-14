"""Layer 2: the tool system. Importing this package registers every built-in."""

from praxis.runtime.tools import builtin  # noqa: F401  (registration side effect)
from praxis.runtime.tools.base import Category, Tool, ToolContext, ToolSet, register_tool

__all__ = ["Category", "Tool", "ToolContext", "ToolSet", "register_tool"]
