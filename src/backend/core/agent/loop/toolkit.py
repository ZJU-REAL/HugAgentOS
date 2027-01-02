"""Toolkit visibility filter and execution-surface freezing."""

from __future__ import annotations

import asyncio
import inspect
import json
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Awaitable, Callable, Mapping, Optional, cast

from agentscope.message import TextBlock, ToolResultState
from agentscope.tool import RegisteredTool, Toolkit
from agentscope.tool._response import ToolChunk, ToolResponse
from core.agent.tools.permissions import ToolPermissionService
from core.foundation.harness.execution_manifest import canonical_json, stable_tool_schema_order
from core.models.chat.tool_schemas import FrozenToolSchemas
from core.workspace.sandbox.permissions.tickets import CURRENT_PERMISSION_TICKET
from jinja2 import Template


@dataclass(frozen=True)
class ExecutionSurfaceSnapshot:
    """One generation shared by manifest construction, model requests and dispatch.

    Everything that depends only on the enumerated tool set is derived here, once:
    the canonical schemas (evidence), the schema value every model request of this
    generation receives, and the name index tool dispatch looks tools up in.
    """

    generation: int
    groups: tuple[str, ...]
    _tool_schemas_json: str
    skill_instructions: Optional[str]
    # Read-only ``name -> RegisteredTool`` for this generation's groups, ontology
    # and ``Skill`` filtering applied: what AgentScope's availability check and
    # ``call_tool`` would otherwise re-enumerate (tools *and* skills) per call.
    tools: Mapping[str, RegisteredTool]
    # Decoded once and shared by every model request of this generation; providers
    # memoize their wire form on it. Read-only by contract (pinned by tests).
    model_tool_schemas: FrozenToolSchemas

    @property
    def tool_schemas(self) -> list[dict[str, Any]]:
        """A detached copy for evidence consumers that build their own structures."""
        return cast(list[dict[str, Any]], json.loads(self._tool_schemas_json))


SurfaceListener = Callable[[ExecutionSurfaceSnapshot], Optional[Awaitable[None]]]


def _error_pair(call_id: str, message: str) -> tuple[ToolChunk, ToolResponse]:
    chunk = ToolChunk(content=[TextBlock(type="text", text=message)], state=ToolResultState.ERROR)
    return chunk, ToolResponse(id=call_id).append_chunk(chunk)


class OntologyFilteredToolkit(Toolkit):
    """Hide forbidden tools from model schemas and enforce final dispatch guards."""

    def __init__(self, *args, hidden_tools: set[str] | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.capability_guard = None
        self._ontology_hidden_tools = set(hidden_tools or ())
        self._execution_surface: Optional[ExecutionSurfaceSnapshot] = None
        self._execution_surface_generation = 0
        self._execution_surface_lock = asyncio.Lock()
        self._execution_surface_listener: Optional[SurfaceListener] = None
        self._capture_surface_skills = False
        self._captured_surface_skills = None
        self._tool_permission_service: Optional[ToolPermissionService] = None

    def set_tool_permission_service(self, service: Optional[ToolPermissionService]) -> None:
        self._tool_permission_service = service

    async def call_tool(self, tool_call, state):  # noqa: ANN001
        if self.capability_guard is not None:
            tools = await self._get_available_tools(state.tool_context.activated_groups)
            registered = tools.get(tool_call.name)
            tool = registered.tool if registered is not None else None
            if (
                tool is not None
                and tool.is_mcp
                and not await asyncio.to_thread(self.capability_guard, tool.mcp_name)
            ):
                for item in _error_pair(
                    tool_call.id, "该连接器已停用或当前不可用，本次调用未执行。"
                ):
                    yield item
                return
        service = self._tool_permission_service
        if service is not None and service.registry.contains(tool_call.name):
            ticket = CURRENT_PERMISSION_TICKET.get()
            spec = service.registry.get(tool_call.name)
            valid = (
                ticket is not None
                and ticket.active
                and ticket.matches(tool_call)
                and spec is not None
                and spec.key == ticket.spec_key
            )
            if not valid:
                for item in _error_pair(
                    str(getattr(tool_call, "id", "") or ""),
                    "PermissionEnforcementError: tool dispatch is missing a matching declarative permission ticket",
                ):
                    yield item
                return
        async for item in super().call_tool(tool_call, state):
            yield item

    async def _get_available_tools(self, groups=None):  # noqa: ANN001
        """Serve the frozen surface's index; enumerate only outside a live generation.

        AgentScope asks this for every tool call (availability check, then
        ``call_tool``), and enumeration lists every skill loader — on the desktop a
        per-skill authorization read — only to decide whether the ``Skill`` viewer
        exists, a tool this toolkit always hides. Within a generation the answer
        is fixed; invalidation (plugin activation) drops the snapshot, and the
        next lookups enumerate again until the next model request re-freezes.
        """
        surface = self._execution_surface
        if surface is not None and surface.groups == self._surface_groups(groups):
            return surface.tools
        return await self._enumerate_tools(groups)

    async def _enumerate_tools(self, groups) -> dict[str, RegisteredTool]:  # noqa: ANN001
        tools = await super()._get_available_tools(groups)
        return (
            {k: v for k, v in tools.items() if k not in self._ontology_hidden_tools}
            if self._ontology_hidden_tools
            else tools
        )

    async def _get_available_skills(self, groups=None):  # noqa: ANN001
        skills = await super()._get_available_skills(groups)
        ordered = {name: skills[name] for name in sorted(skills)}
        if self._capture_surface_skills:
            self._captured_surface_skills = ordered
        return ordered

    async def get_tool_schemas(self, groups=None):  # noqa: ANN001
        """Return the frozen generation's shared, read-only model schemas."""
        return (await self.freeze_execution_surface(groups)).model_tool_schemas

    async def get_skill_instructions(self, activated_groups=None) -> Optional[str]:
        return (await self.freeze_execution_surface(activated_groups)).skill_instructions

    @staticmethod
    def _surface_groups(groups) -> tuple[str, ...]:  # noqa: ANN001
        return tuple(sorted({str(g) for g in (groups or []) if str(g)}))

    async def freeze_execution_surface(
        self, groups=None
    ) -> ExecutionSurfaceSnapshot:  # noqa: ANN001
        normalized_groups = self._surface_groups(groups)
        async with self._execution_surface_lock:
            if (
                self._execution_surface is not None
                and self._execution_surface.groups == normalized_groups
            ):
                return self._execution_surface
            self._captured_surface_skills = None
            self._capture_surface_skills = True
            try:
                tools = await self._enumerate_tools(groups)
            finally:
                self._capture_surface_skills = False
            schemas = stable_tool_schema_order([tool.get_tool_schema() for tool in tools.values()])
            skills = self._captured_surface_skills
            if skills is None:
                skills = await self._get_available_skills(groups)
            skill_instructions = None
            if skills:
                skill_instructions = Template(self.skill_instruction_template).render(
                    skills=skills.values(),
                    skill_viewer=self.builtin_skill_viewer.tool.name,
                )
            self._execution_surface_generation += 1
            schemas_json = canonical_json(schemas)
            snapshot = ExecutionSurfaceSnapshot(
                generation=self._execution_surface_generation,
                groups=normalized_groups,
                _tool_schemas_json=schemas_json,
                skill_instructions=skill_instructions,
                tools=MappingProxyType(tools),
                model_tool_schemas=FrozenToolSchemas(json.loads(schemas_json)),
            )
            self._execution_surface = snapshot
            if self._execution_surface_listener is not None:
                result = self._execution_surface_listener(snapshot)
                if inspect.isawaitable(result):
                    await result
            return snapshot

    def invalidate_execution_surface(self) -> None:
        self._execution_surface = None

    def set_execution_surface_listener(self, listener: Optional[SurfaceListener]) -> None:
        self._execution_surface_listener = listener


__all__ = ["ExecutionSurfaceSnapshot", "OntologyFilteredToolkit"]
