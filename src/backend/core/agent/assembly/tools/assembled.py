"""The tools of one agent assembly, from the first registration to the final toolkit."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from agentscope.tool import Toolkit
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope, logger
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.loop.toolkit import OntologyFilteredToolkit
from core.agent.tools.plugin_activation import PluginRuntime
from core.capabilities.skills.loading.toolkit_loader import ParallelRuntimeSkillLoader
from core.foundation.harness import registry

_SKILL_INSTRUCTION_TEMPLATE = (
    "# 技能（Agent Skills）\n"
    "以下是当前可用的技能列表。**技能不是工具，不能直接调用。**\n"
    "当用户请求匹配某技能的描述时，你**必须先**使用 `view_text_file` 工具读取"
    "下方该技能列出的 SKILL.md 路径，然后严格按其中指令执行。\n"
    "**禁止跳过加载步骤直接调用 MCP 工具。**\n\n"
    "# 可用技能（技能名、说明文件、适用场景）：{% for skill in skills %}\n"
    "- `{{ skill.name }}`：`{{ skill.dir }}/SKILL.md` — {{ skill.description }}{% endfor %}"
)


@dataclass
class AssembledTools:
    #: Native tools and skill loaders, in registration order.
    native: ToolAssembly = field(default_factory=ToolAssembly)
    mcp_resources: list[Any] = field(default_factory=list)
    #: Tools of the connector and of the plugin servers the user picked.
    connector_tool_names: list[str] = field(default_factory=list)
    plugin_tool_names: list[str] = field(default_factory=list)

    #: Reads skill metadata and files; a desktop run's knows only what it froze.
    loader: Any = None
    skill_ids: list[str] = field(default_factory=list)
    #: Folders the file tools may read skills from.
    skill_dirs: list[str] = field(default_factory=list)
    loaded_skill_ids: set[str] = field(default_factory=set)

    channel_run: bool = False
    #: A confirmation can be shown to the user and answered while a tool waits.
    approval_available: bool = False
    #: A human is in the loop; without one, writes that need confirming are refused.
    interactive: bool = False
    #: Session of the sandbox tools: main and plan runs share the chat's; "" is ephemeral.
    sandbox_session: Optional[str] = None
    project_scope: Any = None

    ontology_runtime: dict[str, Any] = field(default_factory=dict)
    #: Tools the active ontology workflows forbid.
    hidden_tool_names: set[str] = field(default_factory=set)
    #: Schemas before the tools the prompt stage adds (load_plugin, sub-agents, plan).
    schemas: list[dict[str, Any]] = field(default_factory=list)

    #: What ``load_plugin`` changes mid-run (core.agent.tools.plugin_activation).
    plugin_runtime: Optional[PluginRuntime] = None
    #: ``{"agent": ...}``: lets ``call_subagent`` read the agent built after it.
    subagent_ref: Optional[dict[str, Any]] = None
    plan_tool: bool = False

    def build_toolkit(
        self,
        request: AgentRequest,
        scope: AssemblyScope,
        prepared: Any,
        *,
        include_skills: bool = True,
    ) -> Toolkit:
        """Construct the native Toolkit from everything registered so far.

        "Skill" (AgentScope's builtin SkillViewer) is hidden unconditionally —
        distinct from the ontology forbidden_tools. The Toolkit injects its schema
        on every request whenever any skill is registered, but this stack loads
        skills exclusively through view_text_file (sandbox↔backend path mapping,
        {baseDir} substitution, runtime hint, skill_call observability). A model
        that called Skill instead would bypass all of that and receive
        backend-path content unusable in the sandbox — so the schema is pure
        per-round prefill waste plus a wrong door.
        """
        selected, with_mcp = list(self.native), True
        if request.profile:
            profile = registry.agent_profile(request.profile)
            if profile.tool_filter is not None:
                selected = [tool for tool in selected if profile.tool_filter(tool.name)]
            # The existing MCP resolver already intersects the explicit per-agent list.
            # A profile that does not inherit defaults gets none when the list is empty.
            with_mcp = profile.inherit_default_mcps or bool(request.enabled_mcp_ids)
            include_skills = include_skills and profile.native_skill_prompt
        if with_mcp:
            mcp_tools, clashes = unique_mcp_tools(
                {tool.name for tool in selected}, self.mcp_resources
            )
            for message in clashes:
                if message not in scope.notices:  # the toolkit is built more than once
                    logger.warning("[factory] %s", message)
                    scope.notice(message)
            selected += mcp_tools
        names = [tool.name for tool in selected]
        if len(names) != len(set(names)):
            raise ValueError("Duplicate model-facing tool names")
        built = OntologyFilteredToolkit(
            tools=selected,
            skills_or_loaders=(
                [ParallelRuntimeSkillLoader(self.native.skill_loaders)]
                if include_skills and self.native.skill_loaders
                else None
            ),
            skill_instruction_template=_SKILL_INSTRUCTION_TEMPLATE,
            hidden_tools={*self.hidden_tool_names, "Skill"},
        )
        if prepared is not None:
            built.capability_guard = prepared.tool_guard(scope_id=request.capability_scope)
        return built


def _mcp_label(resource) -> str:
    return getattr(resource, "display_name", None) or resource.name


def unique_mcp_tools(native_names: set, mcp_resources: list) -> tuple[list, list[str]]:
    """MCP tools whose names are free, plus one notice per clashing pair.

    Two MCPs (or an MCP and a native tool) exposing the same tool name must
    not fail the run. The first holder keeps the name — native tools first,
    then MCPs in load order — and later holders lose that tool for this turn.
    """
    native = object()
    holders: dict[str, Any] = {name: native for name in native_names}
    kept, clashes = [], {}
    for resource in mcp_resources:
        for tool in resource.tools:
            holder = holders.setdefault(tool.name, resource)
            if holder is resource:
                kept.append(tool)
            else:
                owner = "内置工具" if holder is native else _mcp_label(holder)
                clashes.setdefault((_mcp_label(resource), owner), []).append(tool.name)
    notices = [
        f"MCP「{label}」的工具 {'、'.join(names)} 与「{owner}」重名，本轮已忽略「{label}」中的这些工具。"
        for (label, owner), names in clashes.items()
    ]
    return kept, notices
