"""Assembly stage: register the native tools the run is allowed."""

from __future__ import annotations

import asyncio
import contextvars

from core.agent.api_access.tools import register_agent_api_tools
from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.construction.model_selection import run_model_choice
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.tools.assembled import AssembledTools
from core.agent.assembly.tools.interactive import register_skill_reader
from core.agent.ports import snapshot_parent_runtime
from core.agent.tools.files.edit_tool import register_edit
from core.agent.tools.files.glob_tool import register_glob
from core.agent.tools.files.grep_tool import register_grep
from core.agent.tools.files.read_image_tool import register_read_image
from core.agent.tools.files.read_tool import register_read
from core.agent.tools.files.write_tool import register_write
from core.agent.tools.job_tool import job_operations, register_run_job
from core.agent.tools.reading.read_artifact_tool import register_read_artifact
from core.agent.tools.reading.read_case_tool import register_read_case
from core.agent.tools.sandbox.artifact_tools import (
    register_sandbox_get_artifact,
    register_sandbox_put_artifact,
)
from core.agent.tools.sandbox.bash_tool import register_bash
from core.agent.tools.sandbox.pin_tool import register_pin_to_workspace
from core.agent.tools.workspace_access import WorkspaceAccess
from core.foundation.config import local_mode
from core.foundation.config.store.execution_options import code_capability_enabled
from core.foundation.db.threads import run_db
from core.foundation.harness import registry
from core.foundation.harness.registry import NativeToolContext, install_tools
from core.foundation.harness.registry.evaluation import register_evaluation_tools
from core.models import vision


async def native_tools(
    request: AgentRequest,
    scope: AssemblyScope,
    selection: CapabilitySelection,
    tools: AssembledTools,
) -> None:
    """Register the sandbox, file and workspace tools into ``tools.native``.

    Which set depends on who runs: a module's agent brings its own, a benchmark and an API
    key get theirs, an account gets the full one unless its chat mode allows no code.
    """
    if request.profile:
        await _register_profile_tools(request, tools)
    elif request.disable_tools:
        return
    elif scope.for_account:
        if not request.turbo_mode or selection.mode.code_exec:
            await _register_account_tools(request, scope, selection, tools)
    elif scope.api is None:
        register_evaluation_tools(
            tools.native,
            scope.evaluation,
            read_only=request.read_only,
            allow_bash=request.allow_bash,
            vision_mode=await asyncio.to_thread(
                vision.resolve_vision_mode, request.model_provider_id or ""
            ),
        )
    else:
        register_skill_reader(request, tools)
        register_agent_api_tools(
            tools.native,
            scope.api,
            read_only=request.read_only or not request.allow_bash,
            skill_dirs={sid: tools.loader.get_skill_dir(sid) for sid in tools.skill_ids},
        )


async def _register_profile_tools(request: AgentRequest, tools: AssembledTools) -> None:
    # A profile's registration reads the database. What it binds in the context (the Personal Agent's
    # execution fence) must hold for the run, so it is carried back from the worker thread.
    context = contextvars.copy_context()
    register = registry.agent_profile(request.profile).register_tools
    await run_db(context.run, register, tools.native, request, loader=tools.loader)
    for var, value in context.items():
        if var.get(None) is not value:
            var.set(value)


async def _register_account_tools(
    request: AgentRequest,
    scope: AssemblyScope,
    selection: CapabilitySelection,
    tools: AssembledTools,
) -> None:
    """Skill, sandbox, file and workspace tools; feature modules add theirs in between."""
    toolkit = tools.native
    contribution = NativeToolContext(
        request,
        tools.interactive,
        tools.channel_run,
        tools.sandbox_session,
        tools.project_scope,
        tools.skill_ids,
    )
    access = WorkspaceAccess(
        user_id=request.current_user_id,
        chat_id=request.chat_id,
        sandbox_session_id=tools.sandbox_session,
        project_folder_name=(request.project_ctx or {}).get("project_folder_name") or None,
        scope=tools.project_scope,
    )
    register_skill_reader(request, tools)
    register_read_case(toolkit, user_id=str(request.current_user_id or ""))
    if request.allow_bash:
        register_bash(toolkit, access, loader=tools.loader, source_run_id=request.run_id)
    if not request.read_only:
        register_sandbox_put_artifact(toolkit, access)
    if not local_mode.local_mode_enabled():
        register_sandbox_get_artifact(toolkit, access)
    await install_tools("after_sandbox", toolkit, contribution)

    # Decided once per build from the model this run will actually use, by the
    # same rule model selection applies (child/shared provider, selection, role).
    # Model lookups may read the configuration revision, so this runs in a
    # worker thread.
    vision_mode = await asyncio.to_thread(
        lambda: vision.resolve_vision_mode(
            run_model_choice(request, scope.shared_subagent_model).provider_id
        )
    )
    _register_file_tools(request, tools, vision_mode, access)
    await install_tools("after_image", toolkit, contribution)

    register_pin_to_workspace(
        toolkit, scope=tools.project_scope, sandbox_session_id=tools.sandbox_session
    )
    if request.workflow_mode and not request.isolated and tools.sandbox_session:
        register_run_job(
            toolkit,
            job_operations(
                user_id=request.current_user_id or "",
                chat_id=request.chat_id,
                sandbox_session_id=tools.sandbox_session,
                allowed_tools=sorted(selection.servers.keys),
                project_ctx=request.project_ctx,
                model_name=request.model_name,
                model_provider_id=request.model_provider_id,
                parent_runtime=snapshot_parent_runtime(
                    request,
                    skill_ids=tools.skill_ids,
                    mcp_ids=selection.servers.keys,
                    sandbox_session_id=tools.sandbox_session,
                    progressive=selection.plugins if request.user_agent is None else None,
                ),
            ),
        )
    await install_tools("after_workflow", toolkit, contribution)


def _register_file_tools(
    request: AgentRequest, tools: AssembledTools, vision_mode: str, access: WorkspaceAccess
) -> None:
    toolkit = tools.native
    if code_capability_enabled():
        register_read(toolkit, access, vision_mode=vision_mode)
        if not request.read_only:
            register_edit(toolkit, access)
            register_write(toolkit, access)
        register_glob(toolkit, access)
        register_grep(toolkit, access)
    register_read_artifact(toolkit, user_id=request.current_user_id)
    register_read_image(toolkit, access, vision_mode=vision_mode)
