"""The child's side of a sub-agent dispatch: build the agent, run it, return what it produced.

A sub-agent runs as its own task on the parent's event loop, in a fresh, empty
ContextVar context: none of the parent run's context (tool-call id, workspace,
run bindings) leaks into it, while loop-bound clients (models, HTTP clients,
Redis) are shared with the parent instead of being rebuilt per call. MCP clients
are safe to share a loop because every session is owned by a dedicated task.

Read :func:`run_subagent` first.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from agentscope.message import Msg
from core.agent.context.items import make_text_context_item
from core.agent.context.messages.history import extract_messages_from_context, session_to_msgs
from core.agent.context.messages.live_input import next_request_sequence, render_context_item
from core.agent.loop import pinned_files
from core.agent.loop.streaming.stream_events import is_delta_event
from core.agent.mcp.cleanup import close_clients
from core.agent.tools.sandbox.session import resolve_sandbox_session
from core.capabilities.agents import builtin
from core.capabilities.agents.edition import UserAgentService
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.harness.constants import KIND_USER_INPUT, POLICY_NEVER
from core.workspace.projects.local_workspace import child_project_context

logger = logging.getLogger(__name__)


def sub_steps(kind: str, payload: Any) -> List[Dict[str, Any]]:
    """The sidebar steps one normalized main-stream event stands for."""
    if kind in ("text_delta", "thinking_delta"):
        sub_type = "content" if kind == "text_delta" else "thinking"
        return [{"sub_type": sub_type, "delta": payload}] if payload else []
    if kind not in ("tool_call_start", "tool_call_delta", "tool_call", "tool_result"):
        return []
    tool = {"tool_id": payload["id"], "tool_name": payload["name"]}
    if kind == "tool_call_delta":
        return [{"sub_type": kind, **tool, "arguments_delta": payload["delta"]}]
    if kind == "tool_result":
        failed = payload["status"] in {"error", "denied", "interrupted"}
        status = "error" if failed else "success"
        return [{"sub_type": kind, **tool, "output": payload["content"], "status": status}]
    args = payload["args"] if kind == "tool_call" else None
    return [{"sub_type": "tool_call", **tool, "input": args, "status": "running"}]


async def map_subagent_event(stream_mapper: Any, chunk: Any) -> List[Dict[str, Any]]:
    if is_delta_event(chunk):  # one per raw token: nothing to wait for
        return [
            sub
            for kind, payload in stream_mapper.feed_delta(chunk)
            for sub in sub_steps(kind, payload)
        ]
    return [
        sub
        for kind, payload in await stream_mapper.map_event(chunk)
        for sub in sub_steps(kind, payload)
    ]


@dataclass(frozen=True)
class SubagentTask:
    """One delegated piece of work and what its child agent inherits.

    ``resume_messages`` is the context an earlier run of the same child ended with; it
    replaces ``shared_messages`` (the parent's own context), which it already contains.
    With ``emit``, every thinking/tool_call/tool_result/content sub-step is also forwarded
    to the main SSE stream.
    """

    agent_id: str
    agent_name: str
    task: str
    context_summary: str = ""
    user_id: str = ""
    shared_messages: Optional[List[Dict[str, Any]]] = None
    resume_messages: Optional[List[Dict[str, Any]]] = None
    emit: Optional[Callable[[Dict[str, Any]], None]] = None
    ontology_runtime: Optional[Dict[str, Any]] = None
    parent_runtime: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SubagentResult:
    """How a child ended; ``text`` is its reply, or the error when ``ok`` is False.

    ``pinned`` are the files it added via ``pin_to_workspace`` (get_pinned() shape). The
    child has its own workspace ContextVar, so they must be re-pinned in the main context or
    they never reach the user-visible assistant message. ``messages`` is its context after
    the run, for a follow-up dispatch that resumes this same child.
    """

    ok: bool
    text: str
    pinned: List[Dict[str, Any]] = field(default_factory=list)
    messages: List[Dict[str, Any]] = field(default_factory=list)


def _read_user_agent(db: Any, agent_id: str, user_id: str) -> Any:
    agent = UserAgentService(db).get_raw_by_id(agent_id, user_id=user_id)
    # Loaded now: the row is used after its session is closed.
    _ = (
        agent.mcp_server_ids,
        agent.skill_ids,
        agent.kb_ids,
        agent.system_prompt,
        agent.model_provider_id,
        agent.max_iters,
        agent.temperature,
        agent.max_tokens,
        agent.timeout,
    )
    return agent


async def _build_agent(work: SubagentTask) -> Tuple[Any, list]:
    """The child agent and the MCP clients it owns."""
    from core.agent.assembly import AgentRequest, create_agent_executor

    runtime = work.parent_runtime
    builtin_spec = builtin.get_builtin_subagent(work.agent_id)
    if builtin_spec is not None:
        # Its role prompt may come from the database or a file: off the shared loop.
        profile = await run_db(builtin.build_builtin_runtime_profile, builtin_spec, runtime)
    else:
        profile = await run_in_session(_read_user_agent, work.agent_id, work.user_id)
    return await create_agent_executor(
        AgentRequest(
            user_agent=profile,
            current_user_id=work.user_id,
            isolated=True,
            sandbox_session_id=resolve_sandbox_session(
                runtime.get("sandbox_session_id"), runtime.get("chat_id")
            ),
            chat_id=runtime.get("chat_id") if builtin_spec is not None else None,
            run_id=runtime.get("run_id"),
            journal_owner=runtime.get("journal_owner"),
            capability_scope=str(runtime.get("capability_scope") or ""),
            project_ctx=child_project_context(runtime, builtin=builtin_spec is not None),
            channel_origin=runtime.get("channel_origin") if builtin_spec is not None else None,
            automation_run=bool(runtime.get("automation_run")),
            reranker_enabled=bool(runtime.get("reranker_enabled")),
            model_name=runtime.get("model_name"),
            model_provider_id=runtime.get("model_provider_id"),
            chat_mode=runtime.get("chat_mode"),
            ontology_runtime=work.ontology_runtime,
            approval_mode=runtime.get("approval_mode"),
        )
    )


def _task_message(work: SubagentTask, context: list) -> Msg:
    background = [f"对话背景：{work.context_summary}"] if work.context_summary else []
    sequence = next_request_sequence(context)
    return render_context_item(
        make_text_context_item(
            "\n\n".join([*background, f"用户任务：{work.task}"]),
            item_id=f"subagent:delegated_task:{sequence}",
            kind=KIND_USER_INPUT,
            origin="user:delegated_task",
            trust="user",
            created_seq=sequence,
            priority=1_000,
            token_budget=100_000,
            truncation_policy=POLICY_NEVER,
        )
    )


async def _streamed_reply(agent: Any, mcp_clients: list, message: Msg, emit: Callable) -> Any:
    """The child's final message, with every sub-step on the way passed to ``emit``."""
    from core.agent.loop.streaming.streaming_agent import StreamingAgent

    final = None
    mapper = StreamingAgent(agent, mcp_clients)
    mapper.show_thinking = True
    last_progress = time.monotonic()
    async for chunk in agent.reply_stream(inputs=message, yield_final_msg=True):
        if isinstance(chunk, Msg):
            final = chunk
            continue
        try:
            steps = await map_subagent_event(mapper, chunk)
            for step in steps:
                emit(step)
            if steps:
                last_progress = time.monotonic()
            elif time.monotonic() - last_progress >= 5.0:
                last_progress = time.monotonic()
                emit({"sub_type": "progress"})
        except Exception:  # noqa: BLE001
            logger.debug("subagent event map failed (ignored)", exc_info=True)
    for kind, payload in mapper.flush_deltas():
        for step in sub_steps(kind, payload):
            emit(step)
    return final


async def run_subagent(work: SubagentTask) -> SubagentResult:
    """Run a single sub-agent to completion. Failures become a result; cancellation propagates.

    The caller starts it as its own task in an empty ContextVar context
    (``dispatch.SubagentDispatcher``), so the child gets its own workspace state.
    """
    try:
        agent, mcp_clients = await _build_agent(work)
        # The empty context has no workspace state: without one pin_to_workspace has nowhere to land.
        pinned_files.init_state()
        try:
            if seed := (work.resume_messages or work.shared_messages):
                agent.state.context.extend(await run_db(session_to_msgs, seed))
            message = _task_message(work, agent.state.context)
            if work.emit is None:
                reply = await agent.reply(inputs=message)
            else:
                reply = await _streamed_reply(agent, mcp_clients, message, work.emit)
            return SubagentResult(
                True,
                (reply.get_text_content() if reply else "") or "",
                pinned_files.get_pinned(),
                extract_messages_from_context(agent.state.context),
            )
        finally:
            try:
                await close_clients(mcp_clients)
            except BaseException as exc:
                logger.debug("close_clients error (ignored): %s", exc)
    except Exception as e:
        logger.error("subagent failed: agent=%s, error=%s", work.agent_name, e, exc_info=True)
        return SubagentResult(False, str(e)[:200])
