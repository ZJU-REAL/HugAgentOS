"""call_subagent tool — allows the main agent to dispatch tasks to sub-agents.

A sub-agent runs as its own task on the parent's event loop, in a fresh, empty
ContextVar context: none of the parent run's context (tool-call id, workspace,
run bindings) leaks into it, while loop-bound clients (models, HTTP clients,
Redis) are shared with the parent instead of being rebuilt per call. MCP clients
are safe to share a loop because every session is owned by a dedicated task.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.db.threads import run_db, run_in_session
from core.llm.constants import KIND_USER_INPUT, POLICY_NEVER
from core.llm.context.items import make_text_context_item
from core.llm.context.rendering import next_request_sequence, render_context_item
from core.llm.tools._common import resolve_sandbox_session
from core.llm.runtime.stream_events import is_delta_event

logger = logging.getLogger(__name__)


def _shared_ontology_runtime(agent_ref: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not agent_ref or not agent_ref.get("agent"):
        return None
    runtime = getattr(agent_ref["agent"].state, "ontology_runtime", None)
    return runtime if isinstance(runtime, dict) else None


def _sub_steps(kind: str, payload: Any) -> List[Dict[str, Any]]:
    """Adapt one normalized main-stream event to sidebar sub-steps."""
    if kind == "text_delta":
        return [{"sub_type": "content", "delta": payload}] if payload else []
    if kind == "thinking_delta":
        return [{"sub_type": "thinking", "delta": payload}] if payload else []
    if kind == "tool_call_start":
        return [{"sub_type": "tool_call", "tool_id": payload["id"], "tool_name": payload["name"], "input": None, "status": "running"}]
    if kind == "tool_call_delta":
        return [{"sub_type": "tool_call_delta", "tool_id": payload["id"], "tool_name": payload["name"], "arguments_delta": payload["delta"]}]
    if kind == "tool_call":
        return [{"sub_type": "tool_call", "tool_id": payload["id"], "tool_name": payload["name"], "input": payload["args"], "status": "running"}]
    if kind == "tool_result":
        return [{
            "sub_type": "tool_result", "tool_id": payload["id"], "tool_name": payload["name"],
            "output": payload["content"],
            "status": "error" if payload["status"] in {"error", "denied", "interrupted"} else "success",
        }]
    return []


async def _map_subagent_event(stream_mapper: Any, chunk: Any) -> List[Dict[str, Any]]:
    if is_delta_event(chunk):  # one per raw token: mapped synchronously, no generator
        return [sub for kind, payload in stream_mapper.feed_delta(chunk) for sub in _sub_steps(kind, payload)]
    subs: List[Dict[str, Any]] = []
    async for kind, payload in stream_mapper._map_event(chunk):
        subs.extend(_sub_steps(kind, payload))
    return subs


async def run_subagent(
    agent_id: str,
    agent_name: str,
    task: str,
    context_summary: str,
    current_user_id: str,
    shared_messages: Optional[List[Dict[str, Any]]] = None,
    emit: Optional[Callable[[Dict[str, Any]], None]] = None,
    ontology_runtime: Optional[Dict[str, Any]] = None,
    parent_runtime: Optional[Dict[str, Any]] = None,
    resume_messages: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bool, str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Run a single sub-agent to completion.

    Returns ``(True, response_text, pinned_files, final_messages)`` on success,
    ``(False, error_message, [], [])`` on failure. Cancellation propagates.

    The caller starts it as its own task in an empty ContextVar context
    (``tool.call_subagent``), so the child gets its own workspace state.

    ``final_messages`` is the child's context after the run; the caller persists
    it so a follow-up dispatch can resume this same child instead of starting
    over. ``resume_messages`` is such a context from an earlier run — it
    replaces shared-context inheritance, which it already contains.

    ``pinned_files`` are the files the sub-agent added via ``pin_to_workspace``
    (get_pinned() shape) — the sub-agent has its own workspace ContextVar, so
    these must be handed back and re-pinned in the main context or they never
    reach the user-visible assistant message.

    When ``emit`` is provided, the sub-agent is consumed **in streaming mode**
    (``agent.reply_stream``, event by event) and every thinking/tool_call/tool_result/content
    sub-step is bypass-forwarded back to the main SSE stream via ``emit``; with ``emit``
    None the behavior matches the old implementation (final text only). The returned text
    is always taken from the reply's **final Msg** — fully equivalent to the old
    ``agent.reply()``, leaving the tool result the main agent receives unchanged.
    """
    async def _inner() -> Tuple[bool, str, List[Dict[str, Any]], List[Dict[str, Any]]]:
        from agentscope.message import Msg
        from core.capabilities.agents.builtin import build_builtin_runtime_profile, get_builtin_subagent
        from core.capabilities.agents.edition import UserAgentService
        from core.llm.factory import create_agent_executor
        from core.llm.mcp.manager import close_clients
        from core.llm.runtime import workspace as _ws
        from core.llm.runtime.message_compat import extract_messages_from_context, session_to_msgs
        from core.llm.runtime.streaming import StreamingAgent
        from core.projects.local_workspace import child_project_context

        builtin_spec = get_builtin_subagent(agent_id)
        if builtin_spec is not None:
            # Its role prompt may come from the database or a file: off the shared loop.
            user_agent = await run_db(build_builtin_runtime_profile, builtin_spec, parent_runtime)
        else:
            def _load_user_agent(db):
                ua = UserAgentService(db).get_raw_by_id(agent_id, user_id=current_user_id)
                _ = (ua.mcp_server_ids, ua.skill_ids, ua.kb_ids, ua.system_prompt,
                     ua.model_provider_id, ua.max_iters, ua.temperature, ua.max_tokens, ua.timeout)
                return ua
            user_agent = await run_in_session(_load_user_agent)

        runtime = parent_runtime or {}
        sub_session_id = resolve_sandbox_session(runtime.get("sandbox_session_id"), runtime.get("chat_id"))
        agent, mcp_clients = await create_agent_executor(
            user_agent=user_agent, current_user_id=current_user_id, isolated=True,
            sandbox_session_id=sub_session_id,
            chat_id=runtime.get("chat_id") if builtin_spec is not None else None,
            run_id=runtime.get("run_id"), journal_owner=runtime.get("journal_owner"),
            capability_scope=str(runtime.get("capability_scope") or ""),
            project_ctx=child_project_context(runtime, builtin=builtin_spec is not None),
            channel_origin=runtime.get("channel_origin") if builtin_spec is not None else None,
            automation_run=bool(runtime.get("automation_run")),
            reranker_enabled=bool(runtime.get("reranker_enabled")),
            model_name=runtime.get("model_name"), model_provider_id=runtime.get("model_provider_id"),
            chat_mode=runtime.get("chat_mode"), ontology_runtime=ontology_runtime,
            approval_mode=runtime.get("approval_mode"),
        )
        # The sub-agent's task starts from an empty context → no workspace state.
        # Initialize one so the sub-agent's pin_to_workspace has somewhere to land; after the
        # run, get_pinned() hands the files back to the main context for re-pinning —
        # otherwise files pinned to the workspace are lost and never shown in the main conversation.

        _ws.init_state()
        try:
            if seed := (resume_messages or shared_messages):
                agent.state.context.extend(await run_db(session_to_msgs, seed))
            prompt = "\n\n".join([*([f"对话背景：{context_summary}"] if context_summary else []), f"用户任务：{task}"])
            request_seq = next_request_sequence(agent.state.context)
            user_msg = render_context_item(make_text_context_item(
                prompt, item_id=f"subagent:delegated_task:{request_seq}", kind=KIND_USER_INPUT,
                origin="user:delegated_task", trust="user", created_seq=request_seq,
                priority=1_000, token_budget=100_000, truncation_policy=POLICY_NEVER,
            ))

            if emit is None:
                result = await agent.reply(inputs=user_msg)
                return True, result.get_text_content() or "", _ws.get_pinned(), extract_messages_from_context(agent.state.context)

            final_msg = None
            stream_mapper = StreamingAgent(agent, mcp_clients)
            stream_mapper._enable_thinking = True
            _last_progress = time.monotonic()
            async for chunk in agent.reply_stream(inputs=user_msg, yield_final_msg=True):
                if isinstance(chunk, Msg):
                    final_msg = chunk
                    continue
                try:
                    subs = await _map_subagent_event(stream_mapper, chunk)
                    for sub in subs:
                        emit(sub)
                    if subs:
                        _last_progress = time.monotonic()
                    elif time.monotonic() - _last_progress >= 5.0:
                        _last_progress = time.monotonic()
                        emit({"sub_type": "progress"})
                except Exception:  # noqa: BLE001
                    logger.debug("subagent event map failed (ignored)", exc_info=True)
            for kind, payload in stream_mapper._deltas.drain():
                for sub in _sub_steps(kind, payload):
                    emit(sub)
            return True, (final_msg.get_text_content() if final_msg else "") or "", _ws.get_pinned(), extract_messages_from_context(agent.state.context)
        finally:
            try:
                await close_clients(mcp_clients)
            except BaseException as exc:
                logger.debug("close_clients error (ignored): %s", exc)

    try:
        return await _inner()
    except Exception as e:
        logger.error("subagent failed: agent=%s, error=%s", agent_name, e, exc_info=True)
        return False, str(e)[:200], [], []
