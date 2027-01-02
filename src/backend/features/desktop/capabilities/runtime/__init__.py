"""Public capability runtime API; state and operations have one-way dependencies."""

from features.desktop.capabilities.runtime.connectors import bind_mcp, pin_agent_definition, references
from features.desktop.capabilities.runtime.dependencies import preflight, validate_activation
from features.desktop.capabilities.runtime.preparation import prepare
from features.desktop.capabilities.runtime.state import (
    PreparedRun, frozen_loader, get, rebuild, record_tool_scope, require_root_tool_scope, save, validate,
    view_for_execution,
)
from core.foundation.harness.registry.capability_runtime import child_scope

__all__ = [
    "child_scope",
    "PreparedRun",
    "get",
    "validate",
    "rebuild",
    "save",
    "frozen_loader",
    "view_for_execution",
    "record_tool_scope",
    "require_root_tool_scope",
    "prepare",
    "bind_mcp",
    "pin_agent_definition",
    "references",
    "preflight",
    "validate_activation",
]
