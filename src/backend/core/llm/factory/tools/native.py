"""Agent assembly phase: native tools."""

from __future__ import annotations

import asyncio
import contextvars

from core.config.store.execution_options import code_capability_enabled
from core.db.threads import run_db
from core.harness.registry import NativeToolContext, install_tools
from core.llm.factory.request import AgentRequest
from core.llm.tools import (
    register_bash, register_edit, register_glob, register_grep, register_pin_to_workspace,
    register_read, register_read_artifact, register_read_image, register_sandbox_get_artifact,
    register_sandbox_put_artifact, register_sandboxed_view_text_file, register_write,
)


async def native_tools(
    request: AgentRequest,
    *,
    _api_scope,
    _eval_scope,
    _interactive,
    _is_channel_run,
    _log,
    _proj_scope,
    _sbx_sess,
    _shared_subagent_cfg,
    _turbo_code_exec,
    allowed_skill_dirs,
    enabled_mcp_keys,
    loaded_skill_ids,
    loader,
    skill_ids_to_register,
    toolkit,
    _progressive=None,
):
    if request.profile:
        from core.harness.registry import agent_profile

        # A profile's registration reads the database. What it binds in the context (the Personal Agent's
        # execution fence) must hold for the run, so it is carried back from the worker thread.
        context = contextvars.copy_context()
        await run_db(context.run, agent_profile(request.profile).register_tools, toolkit, request, loader=loader)
        for var, value in context.items():
            if var.get(None) is not value:
                var.set(value)
        return

    if (
        not request.disable_tools
        and (not request.turbo_mode or _turbo_code_exec)
        and _api_scope is None
        and _eval_scope is None
    ):
        from core.config.local_mode import local_mode_enabled
        from core.llm.tools.read_case_tool import register_read_case
        from core.models.vision import resolve_vision_mode

        register_sandboxed_view_text_file(
            toolkit, allowed_skill_dirs, loader,
            loaded_skill_ids=loaded_skill_ids, user_id=request.current_user_id,
            user_question=request.user_query or "",
        )
        register_read_case(toolkit, user_id=str(request.current_user_id or ""))

        sbx_kw = dict(chat_id=request.chat_id, sandbox_session_id=_sbx_sess, user_id=request.current_user_id)
        if request.allow_bash:
            register_bash(toolkit, loader=loader, source_run_id=request.run_id, scope=_proj_scope, **sbx_kw)
        if not request.read_only:
            register_sandbox_put_artifact(toolkit, **sbx_kw)
        if not local_mode_enabled():
            register_sandbox_get_artifact(toolkit, scope=_proj_scope, **sbx_kw)

        contribution_context = NativeToolContext(
            request, _interactive, _is_channel_run, _sbx_sess, _proj_scope,
            skill_ids_to_register, enabled_mcp_keys, _log,
        )
        await install_tools("after_sandbox", toolkit, contribution_context)

        _proj_folder_name = (request.project_ctx or {}).get("project_folder_name") or None

        # Decided once per build from the model this run will actually use, by the
        # same rule model selection applies (child/shared provider, selection, role).
        # Model lookups may read the configuration revision, so this runs in a
        # worker thread.
        from core.llm.factory.runtime.model_selection import run_model_choice

        _vision_mode = await asyncio.to_thread(
            lambda: resolve_vision_mode(run_model_choice(request, _shared_subagent_cfg).provider_id)
        )
        fs_kw = {**sbx_kw, "project_folder_name": _proj_folder_name, "scope": _proj_scope}

        if code_capability_enabled():
            register_read(toolkit, vision_mode=_vision_mode, **fs_kw)
            if not request.read_only:
                register_edit(toolkit, **fs_kw)
                register_write(toolkit, **fs_kw)
            register_glob(toolkit, **fs_kw)
            register_grep(toolkit, **fs_kw)

        register_read_artifact(toolkit, user_id=request.current_user_id)
        register_read_image(toolkit, vision_mode=_vision_mode, **fs_kw)
        await install_tools("after_image", toolkit, contribution_context)
        register_pin_to_workspace(toolkit, scope=_proj_scope, sandbox_session_id=_sbx_sess)

        if request.workflow_mode and not request.isolated and _sbx_sess:
            from core.llm.ports import snapshot_parent_runtime
            from core.llm.tools.job_tool import register_run_job

            register_run_job(
                toolkit,
                user_id=request.current_user_id or "",
                chat_id=request.chat_id,
                sandbox_session_id=_sbx_sess,
                allowed_tools=sorted(enabled_mcp_keys or []),
                project_ctx=request.project_ctx,
                model_name=request.model_name,
                model_provider_id=request.model_provider_id,
                parent_runtime=snapshot_parent_runtime(
                    request, skill_ids=skill_ids_to_register, mcp_ids=enabled_mcp_keys,
                    sandbox_session_id=_sbx_sess, progressive=_progressive,
                ),
            )
        await install_tools("after_workflow", toolkit, contribution_context)

    if not request.disable_tools and _eval_scope is not None:
        from core.harness.registry.evaluation import register_evaluation_tools
        from core.models.vision import resolve_vision_mode

        register_evaluation_tools(
            toolkit, _eval_scope, read_only=request.read_only, allow_bash=request.allow_bash,
            vision_mode=await asyncio.to_thread(resolve_vision_mode, request.model_provider_id or ""),
        )

    if not request.disable_tools and _api_scope is not None:
        from core.llm.api_runtime.agent_tools import register_agent_api_tools

        register_sandboxed_view_text_file(
            toolkit, allowed_skill_dirs, loader,
            loaded_skill_ids=loaded_skill_ids, user_id=request.current_user_id,
            user_question=request.user_query or "",
        )
        register_agent_api_tools(
            toolkit, _api_scope, read_only=request.read_only or not request.allow_bash,
            skill_dirs={sid: loader.get_skill_dir(sid) for sid in skill_ids_to_register or []},
        )
