"""Assembly stage: a restricted chat mode replaces the agent's capabilities with its own set."""

from __future__ import annotations

from typing import Any

from core.agent.assembly.capability_selection import CapabilitySelection, ModeBindings, merged
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.selection import capabilities
from core.foundation.config.store import execution_options
from core.foundation.db.threads import run_db


def _mode_set(spec: Any) -> tuple[ModeBindings, list[str], list[str]]:
    """The mode's bindings, skills and MCP servers; the saved turbo options without a mode row."""
    if spec is None:
        bindings = ModeBindings(
            manual_invoke=execution_options.turbo_manual_invoke_enabled(),
            plugin_ids=tuple(execution_options.turbo_plugin_ids()),
        )
        return (
            bindings,
            list(execution_options.turbo_skill_ids()),
            sorted(execution_options.turbo_mcp_server_ids()),
        )
    # 模式表是真源：这几个取值全部来自 chat_modes 那一行。
    bindings = ModeBindings(
        manual_invoke=bool(getattr(spec, "manual_invoke_enabled", True)),
        plugin_ids=tuple(getattr(spec, "plugin_ids", ()) or ()),
        code_exec=bool(getattr(spec, "code_exec_enabled", False)),
    )
    return (
        bindings,
        list(getattr(spec, "skill_ids", ()) or ()),
        list(getattr(spec, "mcp_server_ids", ()) or ()),
    )


def _named(ids: Any) -> list[str]:
    return [i for i in ids or [] if isinstance(i, str) and i.strip()]


async def mode_bindings(
    request: AgentRequest, scope: AssemblyScope, selection: CapabilitySelection
) -> None:
    """Replace the request's skills and servers by the restricted mode's own set.

    Reads ``request.mode_spec`` and what the user summoned; does nothing in an unrestricted
    mode. Writes ``selection.mode``, the enabled skills and servers, and the request's
    ``read_only`` / ``allow_bash`` limits.
    """
    if not request.turbo_mode:
        return
    selection.mode, mode_skill_ids, mode_mcp_ids = _mode_set(request.mode_spec)
    required = scope.required
    if not selection.mode.manual_invoke:
        # Manual summoning disabled by ops: turbo is strictly its own set.
        if required.connector_ids or required.plugin_id or required.skill_id:
            raise RuntimeError(
                "当前对话模式禁止手动调用技能、连接器或插件；" "本轮已停止，未静默忽略用户选择。"
            )
        request.turbo_explicit_skill_ids = None
        request.turbo_explicit_mcp_ids = None
        request.visible_subagents = None
    # Admin-configured turbo plugins, expanded into their component skills +
    # MCPs. A plugin is the installable/removable unit — some capabilities
    # (e.g. a crawler, a ticket system) ship only as a plugin and have no
    # loose MCP row to pick, so without this they were unreachable in turbo.
    plugin_skill_ids, plugin_mcp_ids = await run_db(
        capabilities.expand_plugin_bindings,
        list(selection.mode.plugin_ids),
        user_id=request.current_user_id,
    )
    # Skills in turbo = admin-configured set (turbo.skill_ids + those bundled
    # with a configured plugin) + the ones explicitly summoned this turn.
    # With none of the three the agent carries no skills at all (and no skill
    # list enters the prompt) — the original quick-lookup contract.
    request.enabled_skill_ids = merged(
        mode_skill_ids, _named(plugin_skill_ids), _named(request.turbo_explicit_skill_ids)
    )
    request.top_level_chat = False
    if not selection.mode.code_exec:
        request.read_only = True
        request.allow_bash = False
    # The turbo tool surface comes from admin config alone — deliberately
    # NOT intersected with catalog/user enable-disable state. Explicitly
    # summoned plugin MCPs are appended on top; MCPs bound to a summoned
    # skill merge in the progressive stage.
    request.enabled_mcp_ids = merged(
        mode_mcp_ids, _named(plugin_mcp_ids), _named(request.turbo_explicit_mcp_ids)
    )
