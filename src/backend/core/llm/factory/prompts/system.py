"""Agent assembly phase: system prompt."""

from __future__ import annotations

import os
from typing import Any, Dict

from core.config.store.execution_options import auto_plan_entry_enabled, code_capability_enabled
from core.db.threads import run_db
from core.llm import prompt_rendering
from core.llm.factory.defaults import _WORKFLOW_MODE_HINT
from core.llm.factory.prompts.scheduled_task import attach_scheduled_task
from core.llm.factory.request import AgentRequest
from core.llm.runtime.project_environment import validate_project_environment
from core.llm.tools.plugin_activation import register_load_plugin
from core.ontology.runtime_pack import render_runtime_prompt
from prompts.prompt_runtime import build_subagent_system_prompt, build_system_prompt


def _maybe_desktop_text(text: str) -> str:
    from core.config.local_mode import local_mode_enabled

    if local_mode_enabled():
        from prompts.desktop_workspace import desktop_prompt_text

        return desktop_prompt_text(text)
    return text


def _append_section(
    system_prompt: str, manifest_builder, section_id: str, content: str, *, sep: str = "\n\n", **meta: Any,
) -> str:
    if not content:
        return system_prompt
    manifest_builder.add_prompt_section(section_id, content, **meta)
    return system_prompt + sep + content


def _inject_ontology(
    system_prompt: str, manifest_builder, ontology_runtime, *, log, elapsed, label: str, extra_log: str = "",
) -> str:
    if not (prompt := render_runtime_prompt(ontology_runtime)):
        return system_prompt
    system_prompt = _append_section(
        system_prompt, manifest_builder, "runtime/ontology", prompt,
        origin="ontology:runtime", trust="governed_runtime", priority=850,
        cache_class="run", version=str(ontology_runtime.get("revision") or "1"), sensitive=True,
    )
    log.info("[factory] +%s %s (%d chars%s)", elapsed(), label, len(prompt), extra_log)
    return system_prompt


def _attach_progressive_plugins(
    system_prompt: str, manifest_builder, progressive,
    *, request: AgentRequest, toolkit, enabled_mcp_keys, loader, allowed_skill_dirs,
    tool_approval_available: bool, ontology_runtime, persist: bool | None = None, activated_slugs=None,
) -> tuple[str, Dict[str, Any]]:
    from core.capabilities.plugins import runtime as _plug

    system_prompt = _append_section(
        system_prompt, manifest_builder, "runtime/plugin_directory",
        _plug.build_plugin_directory_section(progressive.directory),
        origin="plugin:directory", trust="configured_service", priority=820,
        cache_class="capability_set", version="1", sensitive=True,
    )
    plugin_runtime: Dict[str, Any] = {
        "activated_slugs": set(activated_slugs) if activated_slugs is not None else set(),
        "connected_keys": set(enabled_mcp_keys),
        "toolkit": None, "permission_context": None, "close_list": None,
        "loader": loader, "allowed_skill_dirs": allowed_skill_dirs,
        "chat_id": request.chat_id, "user_id": request.current_user_id,
        "project_environment": request.project_environment,
        "project_environment_validate": lambda: validate_project_environment(request),
        "enabled_kb_ids": request.enabled_kb_ids, "channel_origin": request.channel_origin,
        "reranker_enabled": request.reranker_enabled, "approval_available": tool_approval_available,
        "ontology_runtime": ontology_runtime,
    }
    if persist is not None:
        plugin_runtime["persist"] = persist
    register_load_plugin(toolkit, progressive.deferred_by_slug(), plugin_runtime)
    return system_prompt, plugin_runtime


async def system_prompt(
    request: AgentRequest,
    *,
    _agent_ref, _elapsed, _log, _manifest_builder, allowed_skill_dirs=None,
    _ontology_hidden_tools, _ontology_runtime, _plan_tool_enabled, _plugin_runtime,
    _progressive, _sbx_sess, _subagent_progressive, _tool_approval_available,
    _turbo_code_exec, cfg, enabled_mcp_keys, kb_catalog_section, loader,
    skill_ids_to_register, tool_schemas, toolkit,
):
    if request.profile:
        from core.harness.registry import agent_profile

        prompt = await agent_profile(request.profile).system_prompt(request)
        return _agent_ref, _plan_tool_enabled, toolkit.plugin_runtime, prompt

    plug_kw = dict(
        request=request, toolkit=toolkit, enabled_mcp_keys=enabled_mcp_keys, loader=loader,
        allowed_skill_dirs=allowed_skill_dirs, tool_approval_available=_tool_approval_available,
        ontology_runtime=_ontology_runtime,
    )

    if request.user_agent is not None:
        prompt = _maybe_desktop_text(await run_db(
            build_subagent_system_prompt, request.user_agent, tool_schemas,
            enabled_mcp_keys, kb_catalog_section=kb_catalog_section,
        ))
        agent_id = getattr(request.user_agent, "agent_id", "") or "configured"
        _manifest_builder.add_prompt_section(
            "subagent/base", prompt, origin=f"user-agent:{agent_id}", trust="user_configured",
            priority=10, cache_class="agent", version=str(getattr(request.user_agent, "updated_at", "") or "1"),
            reference=f"agent:{agent_id}", sensitive=True,
        )
        _log.info("[factory] +%s subagent system prompt built (%d chars)", _elapsed(), len(prompt))
        prompt = _inject_ontology(prompt, _manifest_builder, _ontology_runtime, log=_log, elapsed=_elapsed, label="subagent ontology contract injected")
        if _subagent_progressive is not None:
            prompt, _plugin_runtime = _attach_progressive_plugins(prompt, _manifest_builder, _subagent_progressive, persist=False, **plug_kw)
            _log.info(
                "[factory] +%s subagent progressive plugins: %d deferred (skills=%d, mcp=%d)",
                _elapsed(), len(_subagent_progressive.deferred),
                len(_subagent_progressive.deferred_skill_ids), len(_subagent_progressive.deferred_mcp_ids),
            )
        return _agent_ref, _plan_tool_enabled, _plugin_runtime, prompt

    mode_prompt = ""
    if request.mode_spec is not None:
        if mode_prompt_text := getattr(request.mode_spec, "prompt_text", None):
            mode_prompt = str(mode_prompt_text)
        elif (mode_prompt_kind := getattr(request.mode_spec, "prompt_kind", None)) and mode_prompt_kind != "turbo":
            mode_prompt = await run_db(prompt_rendering.render_kind_segment, mode_prompt_kind, fs_fallback=False)

    if (request.turbo_mode and not _turbo_code_exec) or mode_prompt:
        is_turbo = request.turbo_mode and not _turbo_code_exec
        prompt = _maybe_desktop_text((mode_prompt or await run_db(prompt_rendering.render_turbo_system_prompt)) if is_turbo else mode_prompt)
        slug = (getattr(request.mode_spec, "slug", None) or "turbo") if is_turbo else getattr(request.mode_spec, "slug", "configured")
        _manifest_builder.add_prompt_section(
            "mode/base", prompt, origin=f"chat-mode:{slug}", trust="admin",
            priority=10, cache_class="mode", version=str(getattr(request.mode_spec, "updated_at", "") or "1"),
        )
        if is_turbo:
            _log.info("[factory] +%s turbo system prompt built (%d chars)", _elapsed(), len(prompt))
        else:
            _log.info("[factory] +%s mode system prompt built (%d chars, slug=%s)", _elapsed(), len(prompt), getattr(request.mode_spec, "slug", "?"))
    else:
        sp_ctx: Dict[str, Any] = {
            "tools": tool_schemas, "mcp_servers": enabled_mcp_keys, "kb_catalog_section": kb_catalog_section,
            "chat_id": request.chat_id, "sandbox_session_id": _sbx_sess, "approval_mode": request.approval_mode,
            **(request.project_ctx or {}),
        }
        prompt = await run_db(build_system_prompt, cfg, ctx=sp_ctx, manifest_builder=_manifest_builder)
        for section, section_content in _manifest_builder.prompt_section_sources():
            if section.id == "runtime/project" and section_content and (start := prompt.rfind(section_content)) >= 0:
                before, after = prompt[:start].rstrip(), prompt[start + len(section_content) :].lstrip()
                prompt = (before + ("\n\n" + after if before and after else after)).strip()
        _log.info("[factory] +%s system prompt built (%d chars)", _elapsed(), len(prompt))

    prompt = _inject_ontology(
        prompt, _manifest_builder, _ontology_runtime,
        log=_log, elapsed=_elapsed, label="ontology contract injected",
        extra_log=f", hidden_tools={len(_ontology_hidden_tools)}",
    )
    if code_capability_enabled() and (not request.turbo_mode or _turbo_code_exec):
        try:
            code_exec_text = await run_db(prompt_rendering.render_kind_segment, "code_exec")
        except Exception:
            code_exec_text = ""
        if code_exec_text:
            prompt = _append_section(
                prompt, _manifest_builder, "runtime/code_capability", code_exec_text,
                origin="prompt-version:code_exec", trust="admin", priority=750, cache_class="capability_set", version="1",
            )
            _log.info("[factory] +%s code execution prompt injected (%d chars)", _elapsed(), len(code_exec_text))

    if _progressive is not None:
        prompt, _plugin_runtime = _attach_progressive_plugins(
            prompt, _manifest_builder, _progressive, activated_slugs=_progressive.activated_slugs, **plug_kw,
        )
        _log.info(
            "[factory] +%s progressive plugins: %d in directory, %d deferred (skills=%d, mcp=%d)",
            _elapsed(), len(_progressive.directory), len(_progressive.deferred),
            len(_progressive.deferred_skill_ids), len(_progressive.deferred_mcp_ids),
        )

    if request.workflow_mode:
        prompt = _append_section(
            prompt, _manifest_builder, "runtime/workflow_mode", _WORKFLOW_MODE_HINT, sep="",
            origin="builtin:workflow_mode", trust="platform", priority=880, cache_class="mode", version="1",
        )
        _log.info("[factory] +%s workflow mode hint injected", _elapsed())

    if request.visible_subagents:
        from core.capabilities.agents.builtin import refresh_builtin_subagents
        from core.llm.subagents.tool import build_subagent_prompt_section, register_subagent_tool

        subagent_parent_runtime = {
            "enabled_skill_ids": list(skill_ids_to_register or []), "enabled_mcp_ids": list(enabled_mcp_keys),
            "enabled_kb_ids": list(request.enabled_kb_ids or []),
            "sandbox_tools_enabled": os.getenv("SANDBOX_TOOLS_ENABLED", "true").lower() == "true",
            "code_capability_enabled": bool(code_capability_enabled()),
            "reranker_enabled": request.reranker_enabled, "model_name": request.model_name,
            "model_provider_id": request.model_provider_id, "chat_mode": request.chat_mode,
            "approval_mode": request.approval_mode, "chat_id": request.chat_id,
            "sandbox_session_id": _sbx_sess, "project_ctx": request.project_ctx,
            "channel_origin": request.channel_origin, "automation_run": request.automation_run,
            "run_id": request.run_id, "journal_owner": request.journal_owner,
            "capability_scope": request.capability_scope,
        }
        request.visible_subagents = refresh_builtin_subagents(request.visible_subagents, subagent_parent_runtime)
        _agent_ref = {"agent": None}
        register_subagent_tool(
            toolkit, request.visible_subagents, request.current_user_id or "",
            agent_ref=_agent_ref, chat_id=request.chat_id, parent_runtime=subagent_parent_runtime,
        )
        prompt = _append_section(
            prompt, _manifest_builder, "runtime/subagent_directory",
            build_subagent_prompt_section(request.visible_subagents),
            origin="subagent:directory", trust="configured_service", priority=830,
            cache_class="capability_set", version="1", sensitive=True,
        )
        _log.info("[factory] +%s subagent tool registered (%d agents)", _elapsed(), len(request.visible_subagents))

    if request.top_level_chat and auto_plan_entry_enabled():
        from core.llm.tools.plan_update import build_plan_update_prompt_section, register_plan_update_tool

        _plan_tool_enabled = True
        register_plan_update_tool(toolkit, chat_id=str(request.chat_id or ""))
        prompt = _append_section(
            prompt, _manifest_builder, "runtime/plan_tool",
            await run_db(build_plan_update_prompt_section),
            origin="builtin:update_plan", trust="platform", priority=840, cache_class="capability_set", version="1",
        )
        _log.info("[factory] +%s update_plan tool registered (chat_id=%s)", _elapsed(), request.chat_id)

    prompt = await attach_scheduled_task(
        request, prompt, toolkit=toolkit, hidden_tools=_ontology_hidden_tools,
        manifest_builder=_manifest_builder, log=_log,
    )
    return _agent_ref, _plan_tool_enabled, _plugin_runtime, prompt
