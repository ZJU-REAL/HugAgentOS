"""Assembly stage: bind the sandbox session and register the tools about the chat itself."""

from __future__ import annotations

from core.agent.assembly.capability_selection import ModeBindings
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.tools.assembled import AssembledTools
from core.agent.tools import ask_user_question_tool
from core.agent.tools.reading.chat_history_tool import register_chat_history_tools
from core.agent.tools.reading.project_instructions_tool import (
    project_instruction_path,
    register_project_instruction_tools,
)
from core.agent.tools.reading.read_artifact_tool import register_read_artifact
from core.agent.tools.reading.skill_tool import register_view_text_file
from core.agent.tools.sandbox.session import resolve_sandbox_session
from core.workspace.projects.edition import project_scope_from_context


async def interactive_tools(
    request: AgentRequest, scope: AssemblyScope, mode: ModeBindings, tools: AssembledTools
) -> None:
    """Settle the sandbox session, then register questions, project notes and chat history.

    Reads the request. Writes ``tools.sandbox_session``, ``project_scope`` and
    ``interactive``, which the native tools are bound to; registers into ``tools.native``.
    """
    scope.log_step("skills registered")
    project = request.project_ctx or {}
    tools.project_scope = project_scope_from_context(project)
    # Effective sandbox session: callers may pass an explicit id to layer sessions
    # (main/plan execution → chat_id persistent kernel; subagent → "" ephemeral).
    # ``None`` means "not specified" → fall back to chat_id (legacy behavior).
    tools.sandbox_session = resolve_sandbox_session(request.sandbox_session_id, request.chat_id)
    # Interactive mode = a human is in the loop and confirmations can be shown
    # (main/plan-execute). Subagents (isolated) have no
    # human in the loop → non-interactive, and §13 rejects /myspace writes
    # outright.
    tools.interactive = not (request.isolated or scope.authority.unattended)

    # Browser-backed model questions are deliberately a top-level standard-chat
    # capability. Channels, automation, plan workers and subagents have no
    # resident composer to answer them; turbo mode keeps its bounded fast path.
    if ask_user_question_tool.should_register_ask_user_question(
        top_level_chat=request.top_level_chat,
        turbo_mode=request.turbo_mode,
        disable_tools=request.disable_tools,
        chat_id=request.chat_id,
    ):
        ask_user_question_tool.register_ask_user_question(
            tools.native, chat_id=request.chat_id, interactive=True
        )
    if request.disable_tools:
        return

    if project.get("project_id"):
        register_project_instruction_tools(
            tools.native,
            project_id=project["project_id"],
            user_id=request.current_user_id,
            allow_write=bool(project.get("project_init")) and not request.read_only,
            local_path=(
                project.get("project_local_path") if project.get("project_is_local") else None
            ),
            instruction_path=project_instruction_path(request.project_ctx),
        )

    # ── 跨会话历史（list_related_chats / read_chat） ──
    # 只读、按 user_id 锁死作用域，注册在收窄/标准两条路之前：用户可以在任何模式下把
    # 一段旧会话引用进来，注入的名片明确要求「细节去 read_chat 取」，模式收窄了工具却
    # 不在，等于让模型对着一张读不开的名片作答。
    if request.current_user_id and scope.for_account:
        register_chat_history_tools(
            tools.native,
            user_id=str(request.current_user_id),
            chat_id=request.chat_id,
            project_id=project.get("project_id"),
        )

    if request.turbo_mode and not mode.code_exec and scope.for_account:
        # Turbo keeps only cross-turn attachment access (the file-context hook
        # references this tool for historical attachments); every other native
        # tool — sandbox/Bash/file ops — is out of scope for quick lookup.
        register_read_artifact(tools.native, user_id=request.current_user_id)
        if tools.skill_ids:
            # An explicitly summoned skill needs its SKILL.md readable (the
            # user-message injection tells the model to view_text_file it).
            # Bash/sandbox stay off: a skill that requires code execution gets
            # explained with a mode-switch suggestion, not executed (see the
            # turbo prompt).
            register_skill_reader(request, tools)


def register_skill_reader(request: AgentRequest, tools: AssembledTools) -> None:
    """Register ``view_text_file``, which opens the run's skills."""
    register_view_text_file(
        tools.native,
        tools.skill_dirs,
        tools.loader,
        loaded_skill_ids=tools.loaded_skill_ids,
        user_id=request.current_user_id,
        user_question=request.user_query or "",
    )
