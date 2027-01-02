"""Assembly stage: write the system prompt and register the tools it introduces."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.prompts.draft import PromptDraft
from core.agent.assembly.prompts.scheduled_task import attach_scheduled_task
from core.agent.assembly.prompts.workflow_mode import workflow_mode_section
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.selection.project_environment import validate_project_environment
from core.agent.assembly.tools.assembled import AssembledTools
from core.agent.constants import MCP_SERVER_GUIDANCE_SECTION_ID
from core.agent.mcp import server_guidance
from core.agent.prompt_pool import rendering as prompt_rendering
from core.agent.subagents.dispatch import SubagentDispatcher, register_call_subagent
from core.agent.subagents.prompts import build_subagent_prompt_section
from core.agent.tools.plan_update import build_plan_update_prompt_section, register_plan_tools
from core.agent.tools.plugin_activation import PluginRuntime, register_load_plugin
from core.capabilities.agents.builtin import refresh_builtin_subagents
from core.capabilities.plugins import progressive_loading as plugin_runtime
from core.foundation.config import local_mode
from core.foundation.config.settings import settings
from core.foundation.config.store.execution_options import (
    auto_plan_entry_enabled,
    code_capability_enabled,
)
from core.foundation.db.threads import run_db
from core.foundation.harness import registry
from core.ontology.enforcement.runtime_pack import render_runtime_prompt
from prompts.desktop_workspace import desktop_prompt_text
from prompts.prompt_config import load_prompt_config
from prompts.prompt_runtime import build_subagent_system_prompt, build_system_prompt

# Sections listing what this set of capabilities offers.
_CAPABILITY_SET = dict(cache_class="capability_set", version="1")


async def write_system_prompt(
    request: AgentRequest,
    scope: AssemblyScope,
    selection: CapabilitySelection,
    tools: AssembledTools,
    draft: PromptDraft,
    *,
    kb_catalog: str,
) -> None:
    """Write the prompt's base and the sections of the run's capabilities into ``draft``.

    Reads the selection and ``tools.schemas``. Also registers the tools whose use the prompt
    explains: ``load_plugin``, ``call_subagent``, ``update_plan`` and the task history.
    """
    await _SystemPromptWriter(request, scope, selection, tools, draft, kb_catalog).write()


def _for_this_host(prompt: str) -> str:
    return desktop_prompt_text(prompt) if local_mode.local_mode_enabled() else prompt


@dataclass(frozen=True)
class _SystemPromptWriter:
    request: AgentRequest
    scope: AssemblyScope
    selection: CapabilitySelection
    tools: AssembledTools
    draft: PromptDraft
    #: The knowledge bases the agent may search, as a prompt section.
    kb_catalog: str

    async def write(self) -> None:
        if self.request.profile:
            profile = registry.agent_profile(self.request.profile)
            self.draft.text = await profile.system_prompt(self.request)
            self.tools.plugin_runtime = self.tools.native.plugin_runtime
        elif self.request.user_agent is not None:
            await self._write_subagent_prompt()
        else:
            await self._write_main_prompt()
        self._append_mcp_guidance()

    async def _write_subagent_prompt(self) -> None:
        request, tools, draft = self.request, self.tools, self.draft
        agent = request.user_agent
        agent_id = getattr(agent, "agent_id", "") or "configured"
        prompt = await run_db(
            build_subagent_system_prompt,
            agent,
            tools.schemas,
            self.selection.servers.keys,
            kb_catalog_section=self.kb_catalog,
        )
        draft.open_with(
            "subagent/base",
            _for_this_host(prompt),
            origin=f"user-agent:{agent_id}",
            trust="user_configured",
            priority=10,
            cache_class="agent",
            version=str(getattr(agent, "updated_at", "") or "1"),
            reference=f"agent:{agent_id}",
            sensitive=True,
        )
        self.scope.log_step("subagent system prompt built (%d chars)", len(draft.text))
        self._append_ontology("subagent ontology contract injected (%d chars)")
        if (plugins := self.selection.plugins) is not None:
            # Not remembered for the chat, which belongs to the parent agent.
            self._attach_plugins(persist=False)
            self.scope.log_step(
                "subagent progressive plugins: %d deferred (skills=%d, mcp=%d)",
                len(plugins.deferred),
                len(plugins.deferred_skill_ids),
                len(plugins.deferred_mcp_ids),
            )

    async def _write_main_prompt(self) -> None:
        request, tools, draft = self.request, self.tools, self.draft
        code_exec = self.selection.mode.code_exec
        if not await self._write_mode_base(code_exec=code_exec):
            await self._write_default_base()
        hidden = len(tools.hidden_tool_names)
        self._append_ontology(f"ontology contract injected (%d chars, hidden_tools={hidden})")
        if code_capability_enabled() and (not request.turbo_mode or code_exec):
            await self._append_code_execution()
        if (plugins := self.selection.plugins) is not None:
            self._attach_plugins(activated_slugs=plugins.activated_slugs)
            self.scope.log_step(
                "progressive plugins: %d in directory, %d deferred (skills=%d, mcp=%d)",
                len(plugins.directory),
                len(plugins.deferred),
                len(plugins.deferred_skill_ids),
                len(plugins.deferred_mcp_ids),
            )
        if request.workflow_mode:
            draft.append(
                "runtime/workflow_mode",
                workflow_mode_section(),
                sep="",
                origin="builtin:workflow_mode",
                trust="platform",
                priority=880,
                cache_class="mode",
                version="1",
            )
            self.scope.log_step("workflow mode hint injected")
        if request.visible_subagents:
            self._attach_subagents()
            self.scope.log_step(
                "subagent tool registered (%d agents)", len(request.visible_subagents)
            )
        if request.top_level_chat and auto_plan_entry_enabled():
            tools.plan_tool = True
            register_plan_tools(tools.native, chat_id=str(request.chat_id or ""))
            draft.append(
                "runtime/plan_tool",
                await run_db(build_plan_update_prompt_section),
                origin="builtin:update_plan",
                trust="platform",
                priority=840,
                **_CAPABILITY_SET,
            )
            self.scope.log_step("update_plan tool registered (chat_id=%s)", request.chat_id)
        await attach_scheduled_task(request, tools, draft)

    async def _write_mode_base(self, code_exec: bool) -> bool:
        """Open with the chat mode's own prompt; False when the mode keeps the default one."""
        request, scope, draft = self.request, self.scope, self.draft
        spec = request.mode_spec
        own = ""
        if spec is not None:
            kind = getattr(spec, "prompt_kind", None)
            if text := getattr(spec, "prompt_text", None):
                own = str(text)
            elif kind and kind != "turbo":
                own = await run_db(prompt_rendering.render_kind_segment, kind, fs_fallback=False)
        quick_lookup = request.turbo_mode and not code_exec
        if not quick_lookup and not own:
            return False
        if quick_lookup:
            own = own or await run_db(prompt_rendering.render_turbo_system_prompt)
            slug = getattr(spec, "slug", None) or "turbo"
        else:
            slug = getattr(spec, "slug", "configured")
        draft.open_with(
            "mode/base",
            _for_this_host(own),
            origin=f"chat-mode:{slug}",
            trust="admin",
            priority=10,
            cache_class="mode",
            version=str(getattr(spec, "updated_at", "") or "1"),
        )
        if quick_lookup:
            scope.log_step("turbo system prompt built (%d chars)", len(draft.text))
        else:
            scope.log_step("mode system prompt built (%d chars, slug=%s)", len(draft.text), slug)
        return True

    async def _write_default_base(self) -> None:
        request, tools, draft = self.request, self.tools, self.draft
        config = load_prompt_config()
        self.scope.log_step("config loaded")
        context: dict[str, Any] = {
            "tools": tools.schemas,
            "mcp_servers": self.selection.servers.keys,
            "kb_catalog_section": self.kb_catalog,
            "chat_id": request.chat_id,
            "sandbox_session_id": tools.sandbox_session,
            "approval_mode": request.approval_mode,
            **(request.project_ctx or {}),
        }
        prompt = await run_db(
            build_system_prompt, config, ctx=context, manifest_builder=draft.manifest
        )
        # The project section travels as a context item of its own, after the prompt.
        for section, content in draft.manifest.prompt_section_sources():
            if (
                section.id == "runtime/project"
                and content
                and (start := prompt.rfind(content)) >= 0
            ):
                before, after = prompt[:start].rstrip(), prompt[start + len(content) :].lstrip()
                prompt = (before + ("\n\n" + after if before and after else after)).strip()
        draft.text = prompt
        self.scope.log_step("system prompt built (%d chars)", len(prompt))

    def _append_ontology(self, step: str) -> None:
        scope, tools, draft = self.scope, self.tools, self.draft
        if not (section := render_runtime_prompt(tools.ontology_runtime)):
            return
        draft.append(
            "runtime/ontology",
            section,
            origin="ontology:runtime",
            trust="governed_runtime",
            priority=850,
            cache_class="run",
            version=str(tools.ontology_runtime.get("revision") or "1"),
            sensitive=True,
        )
        scope.log_step(step, len(section))

    async def _append_code_execution(self) -> None:
        scope, draft = self.scope, self.draft
        try:
            section = await run_db(prompt_rendering.render_kind_segment, "code_exec")
        except Exception:
            return
        if section:
            draft.append(
                "runtime/code_capability",
                section,
                origin="prompt-version:code_exec",
                trust="admin",
                priority=750,
                **_CAPABILITY_SET,
            )
            scope.log_step("code execution prompt injected (%d chars)", len(section))

    def _attach_plugins(self, *, persist: bool = True, activated_slugs=()) -> None:
        """List the deferred plugins and register ``load_plugin``, which activates one mid-run."""
        request, selection, tools, draft = self.request, self.selection, self.tools, self.draft
        plugins = selection.plugins
        draft.append(
            "runtime/plugin_directory",
            plugin_runtime.build_plugin_directory_section(plugins.directory),
            origin="plugin:directory",
            trust="configured_service",
            priority=820,
            sensitive=True,
            **_CAPABILITY_SET,
        )
        # The rest is filled in once the toolkit and the agent exist.
        tools.plugin_runtime = PluginRuntime(
            user_id=request.current_user_id,
            chat_id=request.chat_id,
            loader=tools.loader,
            activated_slugs=set(activated_slugs),
            connected_keys=set(selection.servers.keys),
            allowed_skill_dirs=tools.skill_dirs,
            enabled_kb_ids=request.enabled_kb_ids,
            channel_origin=request.channel_origin,
            reranker_enabled=bool(request.reranker_enabled),
            approval_available=tools.approval_available,
            ontology_runtime=tools.ontology_runtime,
            project_environment=request.project_environment,
            project_environment_validate=lambda: validate_project_environment(request),
            persist=persist,
        )
        register_load_plugin(tools.native, plugins.deferred_by_slug(), tools.plugin_runtime)

    def _attach_subagents(self) -> None:
        """List the sub-agents and register ``call_subagent``, which runs one like this run."""
        request, selection, tools, draft = self.request, self.selection, self.tools, self.draft
        parent_runtime = {
            "enabled_skill_ids": list(tools.skill_ids),
            "enabled_mcp_ids": list(selection.servers.keys),
            "enabled_kb_ids": list(request.enabled_kb_ids or []),
            "sandbox_tools_enabled": settings.sandbox.enabled,
            "code_capability_enabled": bool(code_capability_enabled()),
            "reranker_enabled": request.reranker_enabled,
            "model_name": request.model_name,
            "model_provider_id": request.model_provider_id,
            "chat_mode": request.chat_mode,
            "approval_mode": request.approval_mode,
            "chat_id": request.chat_id,
            "sandbox_session_id": tools.sandbox_session,
            "project_ctx": request.project_ctx,
            "channel_origin": request.channel_origin,
            "automation_run": request.automation_run,
            "run_id": request.run_id,
            "journal_owner": request.journal_owner,
            "capability_scope": request.capability_scope,
        }
        request.visible_subagents = refresh_builtin_subagents(
            request.visible_subagents, parent_runtime
        )
        tools.subagent_ref = {"agent": None}
        register_call_subagent(
            tools.native,
            SubagentDispatcher(
                {agent["agent_id"]: agent for agent in request.visible_subagents},
                request.current_user_id or "",
                chat_id=request.chat_id,
                agent_ref=tools.subagent_ref,
                parent_runtime=parent_runtime,
            ),
        )
        draft.append(
            "runtime/subagent_directory",
            build_subagent_prompt_section(request.visible_subagents),
            origin="subagent:directory",
            trust="configured_service",
            priority=830,
            sensitive=True,
            **_CAPABILITY_SET,
        )

    def _append_mcp_guidance(self) -> None:
        """Add the instructions of the connected MCP servers whose tools the model can see."""
        scope, tools, draft = self.scope, self.tools, self.draft
        visible = {
            str((schema.get("function") or schema).get("name") or "")
            for schema in tools.schemas or []
            if isinstance(schema, dict)
        }
        section = server_guidance.render_mcp_server_section(tools.mcp_resources, visible)
        if section:
            draft.append(
                MCP_SERVER_GUIDANCE_SECTION_ID,
                section,
                sep="\n\n" if draft.text else "",
                origin="mcp:servers",
                trust="configured_service",
                priority=815,
                sensitive=True,
                **_CAPABILITY_SET,
            )
            scope.log_step("MCP server guidance injected (%d chars)", len(section))
