"""Workflow agent() forks the shared main-agent factory and runtime."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any

import core.foundation.auth.accounts.users as users
import core.foundation.db.engine as db_engine
from core.agent.assembly.request import AgentRequest
from core.capabilities.agents.builtin import merge_builtin_subagents
from core.capabilities.agents.edition import UserAgentService

_INFRA_FAILURE_MARKERS = (
    "用量限制",
    "quota",
    "rate limit",
    "too many requests",
    "调用失败",
    "connection error",
    "timeout",
    "timed out",
    "503",
    "502",
    "429",
)


def _looks_like_infra_failure(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _INFRA_FAILURE_MARKERS)


def snapshot_parent_runtime(request, *, skill_ids, mcp_ids, sandbox_session_id, progressive=None):
    """Persist configuration references, never model credentials or chat history."""
    skills, mcps = list(skill_ids or []), list(mcp_ids or [])
    for plugin in getattr(progressive, "directory", ()):
        skills.extend(plugin.skill_ids)
        mcps.extend([*plugin.mcp_ids, *plugin.bound_mcp_ids])
    return deepcopy(
        {
            "enabled_skill_ids": list(dict.fromkeys(skills)),
            "enabled_mcp_ids": list(dict.fromkeys(mcps)),
            "enabled_kb_ids": list(request.enabled_kb_ids or []),
            "subagent_ids": [a["agent_id"] for a in request.visible_subagents or []],
            "sandbox_session_id": sandbox_session_id,
            "workspace_id": request.workspace_id,
            "capability_source_chat_id": request.chat_id,
            "project_ctx": request.project_ctx,
            "model_name": request.model_name,
            "model_provider_id": request.model_provider_id,
            "chat_mode": request.chat_mode,
            "turbo_mode": request.turbo_mode,
            "reranker_enabled": request.reranker_enabled,
            "mode_spec": asdict(request.mode_spec) if request.mode_spec is not None else None,
            "read_only": request.read_only,
            "allow_bash": request.allow_bash,
        }
    )


def resolve_subagents(runtime: dict, user_id: str) -> list[dict]:
    """Recheck current accessibility; never add agents absent from the parent."""
    ids = set(runtime.get("subagent_ids") or [])
    if not ids:
        return []
    with db_engine.SessionLocal() as db:
        agents = UserAgentService(db).list_for_user(user_id)
        disabled = users.UserService(db).get_disabled_builtin_subagent_ids(user_id)
    accessible = merge_builtin_subagents(agents, runtime, disabled_agent_ids=disabled)
    return [a for a in accessible if a["agent_id"] in ids and a.get("is_enabled", True)]


@dataclass(frozen=True)
class DerivedRun:
    """The run an ``agent()`` call executes as, and what it inherits from the submitter."""

    parent_runtime: dict | None
    user_id: str
    chat_id: str
    run_id: str
    journal_owner: str
    model_name: str | None
    model_provider_id: str | None
    project_ctx: dict | None = None
    # Existing tools= hints choose initial MCPs; skills and subagents remain available.
    tools: list[str] | None = None

    @property
    def identity(self) -> dict[str, str]:
        return {
            "chat_id": self.chat_id,
            "run_id": self.run_id,
            "journal_owner": self.journal_owner,
        }


def _fork_request(run: DerivedRun, runtime: dict) -> AgentRequest:
    """The main agent again, forked from the ``runtime`` the job was submitted with."""
    from core.chat.modes.spec import ChatModeSpec

    mode = runtime.get("mode_spec")
    skill_ids = list(runtime.get("enabled_skill_ids") or [])
    mcp_ids = list(runtime.get("enabled_mcp_ids") or [])
    turbo = bool(runtime.get("turbo_mode"))
    return AgentRequest(
        enabled_skill_ids=skill_ids,
        enabled_mcp_ids=mcp_ids if run.tools is None else [m for m in run.tools if m in mcp_ids],
        enabled_kb_ids=list(runtime.get("enabled_kb_ids") or []),
        visible_subagents=resolve_subagents(runtime, run.user_id),
        sandbox_session_id=runtime.get("sandbox_session_id"),
        workspace_id=runtime.get("workspace_id") or "default",
        project_ctx=runtime.get("project_ctx") or run.project_ctx,
        chat_mode=runtime.get("chat_mode"),
        reranker_enabled=bool(runtime.get("reranker_enabled")),
        mode_spec=ChatModeSpec(**mode) if mode else None,
        turbo_mode=turbo,
        turbo_explicit_skill_ids=skill_ids if turbo else None,
        turbo_explicit_mcp_ids=mcp_ids if turbo else None,
        read_only=bool(runtime.get("read_only")),
        allow_bash=runtime.get("allow_bash") is not False,
        approval_mode="full",
        isolated=True,
        derived_main=True,
        capability_source_chat_id=runtime.get("capability_source_chat_id"),
        current_user_id=run.user_id,
        model_name=run.model_name,
        model_provider_id=run.model_provider_id,
        **run.identity,
    )


async def _collect_reply(events) -> tuple[str, bool]:
    """The reply's text, and whether the environment rather than the answer failed."""
    text = ""
    tool_calls = tool_failures = 0
    infra_failure = False
    async for event, payload in events:
        if event == "text_delta":
            text += payload
        elif event == "tool_result":
            result = payload or {}
            tool_calls += 1
            infra = _looks_like_infra_failure(str(result.get("content") or ""))
            infra_failure |= infra
            tool_failures += infra or result.get("status") in ("error", "denied", "interrupted")
        elif event == "error":
            infra_failure = True
            break
    return text, bool(
        infra_failure
        or (tool_calls and tool_failures == tool_calls)
        or _looks_like_infra_failure(text)
    )


async def run_derived_agent(prompt: str, run: DerivedRun) -> tuple[str, bool]:
    """Use the main factory and streaming loop with fresh task-local context."""
    # Loaded with the first agent() call: this module is imported at startup, and the
    # agent factory brings the whole model stack with it.
    from core.agent.assembly import create_agent_executor
    from core.agent.loop import pinned_files as workspace
    from core.agent.loop.streaming.streaming_agent import StreamingAgent
    from core.agent.mcp.cleanup import close_clients

    if not isinstance(run.parent_runtime, dict):
        raise ValueError("作业缺少主智能体运行配置，请重新提交工作流")
    runtime = deepcopy(run.parent_runtime)
    request = _fork_request(run, runtime)
    workspace.init_state()
    agent, clients = await create_agent_executor(request)
    context = {"user_id": run.user_id, "chat_mode": runtime.get("chat_mode"), **run.identity}
    try:
        return await _collect_reply(
            StreamingAgent(agent, clients).stream([{"role": "user", "content": prompt}], context)
        )
    finally:
        await close_clients(clients)


async def run_with_job_fence(awaitable, validate, *, interval=1.0):
    """Cancel the owning agent task when its callback authority or budget expires."""
    try:
        await asyncio.to_thread(validate)
    except BaseException:
        awaitable.close()
        raise
    task = asyncio.create_task(awaitable)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=interval)
            if done:
                return await task
            await asyncio.to_thread(validate)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
