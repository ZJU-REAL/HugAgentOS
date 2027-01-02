"""What a caller asks the assembly for."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class AgentRequest:
    """One agent to build. The assembly narrows it in place, so make one per agent."""

    # ── Who runs it, and where ──────────────────────────────────────────────
    current_user_id: Optional[str] = None
    chat_id: Optional[str] = None
    #: Keys the run's frozen asset bundle, so evidence assembled after the response finds the
    #: versions that were in play. Runs outside a chat bind anonymously.
    run_id: Optional[str] = None
    journal_owner: Optional[str] = None
    #: Separates the capabilities several agents of one run freeze (sub-agents, plan steps).
    capability_scope: str = ""
    #: Memory workspace; part of the frozen memory-policy reference.
    workspace_id: str = "default"
    #: None falls back to ``chat_id``; "" is an ephemeral sandbox.
    sandbox_session_id: Optional[str] = None
    project_ctx: Optional[Dict[str, Any]] = None
    #: Set by the assembly itself (``selection.project_environment``), never by a caller.
    project_environment: Optional[Any] = None
    channel_origin: Optional[Dict[str, Any]] = None
    automation_run: bool = False
    #: Set for a request made with an agent's API key.
    agent_api_scope: Optional[Dict[str, Any]] = None

    # ── What kind of agent ──────────────────────────────────────────────────
    #: A sub-agent's definition; its own capability lists then replace the enabled ones.
    user_agent: Optional[Any] = None
    #: A registered module agent (``core.foundation.harness.registry.AgentProfile``) and that
    #: module's own reference, e.g. the task the dedicated agent works on.
    profile: Optional[str] = None
    profile_ref: Optional[str] = None
    #: Nobody answers its questions: sub-agents, loop workers, job items.
    isolated: bool = False
    #: A fork of the main agent (job items). It re-checks what ``capability_source_chat_id``
    #: activated but never gains later grants.
    derived_main: bool = False
    capability_source_chat_id: Optional[str] = None
    #: 有人看着的主对话。计划工具与向用户提问只认这个正向信号：子智能体、计划步骤、循环、
    #: 渠道、定时任务都保持 False，因此不会出现计划套计划。
    top_level_chat: bool = False
    #: 主智能体正在执行定时任务的这一次触发。automation_run 会传给子智能体、计划步骤和循环迭代，
    #: 这一项只由主智能体入口显式打开。
    scheduled_task_turn: bool = False

    # ── Which model, and how much it may do ─────────────────────────────────
    model_name: Optional[str] = None
    model_provider_id: Optional[str] = None
    #: 按「模型管理 → 角色分配」的哪个角色取默认模型（如 "loop_reviewer"）。低于用户选的模型，
    #: 高于 main_agent 兜底；plan_mode=True 等价于 "plan_agent"。
    model_role: Optional[str] = None
    chat_mode: Optional[str] = None
    max_iters: Optional[int] = None
    #: Tokens of one tool result kept in the context; the offloader keeps the full text
    #: readable. Runs of many rounds pass a tighter cap than chat, because every round
    #: re-sends all accumulated results.
    tool_result_limit: Optional[int] = None

    # ── What it may use ─────────────────────────────────────────────────────
    #: None means the ambient defaults, an empty list means none.
    enabled_skill_ids: Optional[List[str]] = None
    enabled_mcp_ids: Optional[List[str]] = None
    enabled_kb_ids: Optional[List[str]] = None
    visible_subagents: Optional[List[Dict[str, Any]]] = None
    reranker_enabled: bool = False
    memory_enabled: bool = False
    ontology_runtime: Optional[Dict[str, Any]] = None
    disable_tools: bool = False
    #: No tool that changes files is registered. Bash is separate: a hard read-only boundary
    #: also sets ``allow_bash`` to False.
    read_only: bool = False
    allow_bash: bool = True
    #: 权限档 ask / auto / full（core.agent.tools.permissions）。None 表示用户自己存的那一档，
    #: 新起智能体的入口因此不必逐个透传。
    approval_mode: Optional[str] = None

    # ── The chat mode ───────────────────────────────────────────────────────
    plan_mode: bool = False
    #: 用户显式进入的工作流模式；只有它为 True 才注册 run_job 并写入作业脚本写法。
    workflow_mode: bool = False
    #: 这个模式要收窄工具面，收窄成什么由 mode_spec（core.chat.modes.spec.ChatModeSpec）决定；
    #: 没有 mode_spec 时读历史的 turbo.* 配置。
    turbo_mode: bool = False
    mode_spec: Optional[Any] = None
    #: What the user summoned this turn, added to a restricted mode's own set.
    turbo_explicit_skill_ids: Optional[List[str]] = None
    turbo_explicit_mcp_ids: Optional[List[str]] = None

    # ── What the user picked for this turn ──────────────────────────────────
    #: The question this turn answers; skill appendices match cases against it.
    user_query: Optional[str] = None
    #: Summoned skills and servers in any mode. Their plugins are loaded up front, never
    #: deferred, and stay active for the chat.
    invoked_skill_ids: Optional[List[str]] = None
    invoked_mcp_ids: Optional[List[str]] = None
    #: The connector, skill and plugin chosen in the composer. When one turns out
    #: unavailable the prompt says so instead of dropping it silently.
    required_mcp_ids: Optional[List[str]] = None
    required_skill_id: Optional[str] = None
    required_skill_name: Optional[str] = None
    required_plugin_id: Optional[str] = None
    required_plugin_name: Optional[str] = None
    required_plugin_skill_ids: Optional[List[str]] = None
    required_plugin_mcp_ids: Optional[List[str]] = None
