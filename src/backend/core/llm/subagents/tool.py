"""call_subagent tool — allows the main agent to dispatch tasks to sub-agents.

Each sub-agent runs as its own task on the parent's event loop, started from an
empty ContextVar context (see ``execution.run_subagent``). At most
``SUBAGENT_MAX_CONCURRENT`` of them run at once per event loop; further
dispatches wait for a slot.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from agentscope.message import TextBlock
from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk

from core.harness import log_writer
from core.llm.factory.tools.definitions import function_tool
from core.infra.loop_local import loop_local
from core.infra.task_lifecycle import settle_task
from core.llm.constants import SUBAGENT_MAX_CONCURRENT
from core.llm.subagents import sessions as subagent_sessions


from core.llm.subagents.execution import _map_subagent_event, _shared_ontology_runtime, _sub_steps, run_subagent
from core.llm.subagents.prompts import _get_tools_desc as get_tools_desc, build_explicit_subagent_command_hint, build_subagent_mention_hint, build_subagent_prompt_section

logger = logging.getLogger(__name__)


# One gate per event loop: an asyncio.Semaphore binds to the loop it first
# waits on, and tests or worker threads may dispatch from loops of their own.
_concurrency_gates = loop_local(lambda: asyncio.Semaphore(SUBAGENT_MAX_CONCURRENT))


async def _run_bounded(*args: Any) -> Any:
    """Run one sub-agent once a slot is free. Children never dispatch sub-agents
    themselves (their executor gets no ``call_subagent``), so a held slot never
    waits on another one."""
    async with _concurrency_gates.get():
        return await run_subagent(*args)


def _text_chunk(text: str, **extra: Any) -> ToolChunk:
    return ToolChunk(content=[TextBlock(type="text", text=text)], **extra)


def _child_capability_runtime(parent_runtime, agent_id):
    runtime = dict(parent_runtime or {})
    from core.harness.registry.run_capabilities import has_run_capabilities

    if runtime.get("run_id") and has_run_capabilities():
        from core.harness.registry.capability_runtime import child_scope
        from core.harness.tool_call_context import CURRENT_TOOL_CALL_ID

        runtime["capability_scope"] = child_scope(
            str(runtime.get("capability_scope") or ""), "subagent", CURRENT_TOOL_CALL_ID.get(""), agent_id,
        )
    return runtime


def register_subagent_tool(
    toolkit: Toolkit,
    visible_agents: List[Dict[str, Any]],
    current_user_id: str,
    agent_ref: Optional[Dict] = None,
    chat_id: Optional[str] = None,
    parent_runtime: Optional[Dict[str, Any]] = None,
) -> None:
    """Register the call_subagent tool into the main agent's toolkit."""
    agent_map = {a["agent_id"]: a for a in visible_agents}

    async def call_subagent(
        agent_id: str, task: str, context_summary: str = "", resume_session_id: str = "",
    ) -> ToolChunk:
        """调用子智能体执行专业任务。子智能体拥有独立的工具和专业知识。

        需要并行调用多个子智能体时，在同一轮回复中生成多个 call_subagent 调用，
        系统会自动并行执行。分派判据、task 写法、并行约束与续跑规则见系统提示的
        「可用子智能体」一节。

        Args:
            agent_id (`str`):
                要调用的子智能体 ID（参见系统提示中的可用子智能体列表）。
            task (`str`):
                完整的任务描述：要完成什么及为什么、已知的背景信息、需要回答的具体问题。
            context_summary (`str`):
                当前对话的关键背景摘要（可选）。应包含与任务相关的已知事实，
                而非完整对话记录。
            resume_session_id (`str`):
                续跑句柄（可选）。填入上一次调用返回的句柄，该子智能体会在上一轮的
                完整上下文（读过的文件、跑过的命令、犯过的错）上继续；留空则全新启动。

        Returns:
            `ToolChunk`:
                子智能体的执行结果，末尾附带本次的续跑句柄。
                结果对用户不可见，你需要汇总后呈现给用户。
        """
        if agent_id not in agent_map:
            return _text_chunk(f"错误：子智能体 {agent_id} 不存在或无权访问。请检查 ID 是否正确。")

        agent_info = agent_map[agent_id]
        agent_name = agent_info.get("name", agent_id)
        extra_cfg = agent_info.get("extra_config") or {}

        resume_handle = (resume_session_id or "").strip()
        resume_messages: Optional[List[Dict[str, Any]]] = None
        if resume_handle:
            resume_messages = await subagent_sessions.load(
                handle=resume_handle, agent_id=agent_id, user_id=current_user_id,
            )
            if resume_messages is None:
                return _text_chunk(
                    f"续跑句柄 {resume_handle} 已失效或不属于子智能体「{agent_name}」。"
                    "请去掉 resume_session_id 重新分派，并在 task 里补上必要背景。"
                )

        shared_messages = None
        if not resume_messages and extra_cfg.get("shared_context", False) and agent_ref and agent_ref.get("agent"):
            try:
                from core.llm.runtime.message_compat import extract_messages_from_context

                shared_messages = extract_messages_from_context(agent_ref["agent"].state.context)
                logger.info("[subagent_tool] shared_context enabled for agent=%s, messages=%d", agent_name, len(shared_messages))
            except Exception as exc:
                logger.warning("[subagent_tool] shared_context extraction failed: %s", exc)

        from core.llm.subagents import stream as _subagent_stream

        _tool_count = {"n": 0}
        _emit: Optional[Callable[[Dict[str, Any]], None]] = None
        if bool(chat_id) and _subagent_stream.is_active(chat_id):
            try:
                from core.harness.tool_call_context import CURRENT_TOOL_CALL_ID

                parent_tool_id = CURRENT_TOOL_CALL_ID.get("") or ""
            except Exception:  # noqa: BLE001
                parent_tool_id = ""
            sub_run_id = uuid.uuid4().hex[:12]

            def _emit(sub: Dict[str, Any]) -> None:
                if sub.get("sub_type") == "tool_result":
                    _tool_count["n"] += 1
                _subagent_stream.push(chat_id, {
                    "parent_tool_id": parent_tool_id, "sub_run_id": sub_run_id,
                    "agent_id": agent_id, "agent_name": agent_name, **sub,
                })

            _emit({"sub_type": "start", "task": task[:200]})

        builtin_role = extra_cfg.get("builtin_role")
        _run_start = time.monotonic()
        _sub_log_id = uuid.uuid4().hex
        _log_start = asyncio.create_task(log_writer.start_subagent_log({
            "id": _sub_log_id,
            "subagent_name": agent_name,
            "subagent_type": f"builtin_{builtin_role}" if builtin_role else "user_agent",
            "subagent_id": agent_id,
            "input_messages": {"task": task, "context_summary": context_summary, "resume_session_id": resume_handle},
        }))
        _child = _terminal = None

        async def _finish(status: str, *, output: str = "", error: Optional[str] = None) -> None:
            nonlocal _terminal

            async def record_terminal():
                await _log_start
                await log_writer.finish_subagent_log(
                    _sub_log_id, status=status, output_content=output or None,
                    tool_calls_count=_tool_count["n"], error_message=error,
                    duration_ms=int((time.monotonic() - _run_start) * 1000),
                )
                if _emit is not None:
                    _emit({"sub_type": "end", "ok": status == "success", "status": status})

            if _terminal is None:
                _terminal = asyncio.create_task(record_terminal())
            await asyncio.shield(_terminal)

        try:
            await asyncio.shield(_log_start)
            # The parent and child must share one governance run. A shallow
            # copy here would let child activations update nested lists while
            # losing scalar changes such as an escalated review_level.
            ontology_runtime = _shared_ontology_runtime(agent_ref)
            from core.harness.capability_errors import IntegrityFailed

            try:
                child_runtime = _child_capability_runtime(parent_runtime, agent_id)
            except IntegrityFailed:
                await _finish("failed", error="missing durable capability scope")
                return _text_chunk("子智能体缺少可恢复的持久工具调用身份，已拒绝执行。", state="error")

            # An empty context, as a fresh thread would have: nothing of this run's
            # context (tool-call id, workspace, run bindings) reaches the child. It
            # waits for a concurrency slot inside its own task, so cancelling it
            # while it waits drops it before it starts.
            _child = asyncio.get_running_loop().create_task(
                _run_bounded(
                    agent_id,
                    agent_name,
                    task,
                    context_summary,
                    current_user_id,
                    shared_messages,
                    _emit,
                    ontology_runtime,
                    child_runtime,
                    resume_messages,
                ),
                name=f"subagent:{agent_id}",
                context=contextvars.Context(),
            )
            ok, text, sub_pinned, final_messages = await asyncio.shield(_child)

            # Feed the files the sub-agent pinned to its workspace back into the main
            # context's workspace: the sub-agent has its own workspace ContextVar, while
            # the main conversation's wrap-up (meta artifacts + persistence) reads the main
            # context's pinned list — without the feed-back, deliverable files produced by
            # the sub-agent never show up in the main conversation.
            if sub_pinned:
                try:
                    from core.llm.runtime import workspace as _ws

                    for _it in sub_pinned:
                        _ws.pin(
                            file_id=_it.get("file_id"), name=_it.get("name"),
                            mime_type=_it.get("mime_type"), size=_it.get("size"), url=_it.get("url"),
                        )
                    _ws.mark_active()
                except Exception as _exc:  # noqa: BLE001
                    logger.warning("[subagent_tool] re-pin subagent files failed: %s", _exc)

            if not ok:
                await _finish("failed", output=text, error=text)
                return _text_chunk(f"子智能体「{agent_name}」执行出错：{text}")

            logger.info("[subagent_tool] call_subagent completed: agent=%s, task_len=%d, response_len=%d", agent_name, len(task), len(text))
            next_handle = resume_handle or subagent_sessions.new_handle()
            saved = await subagent_sessions.save(
                handle=next_handle, agent_id=agent_id, user_id=current_user_id,
                chat_id=chat_id, messages=final_messages,
            )
            await _finish("success", output=text)
            resume_note = f"\n\n（续跑句柄：{next_handle}。需要该子智能体在此基础上继续时，把 resume_session_id 设为它。）" if saved else ""
            return _text_chunk(f"【{agent_name}】的回复：\n\n{text}{resume_note}")
        except asyncio.CancelledError:
            if _child is not None:
                _child.cancel()

            async def finish_cancelled():
                # Wait for the child to stop, not just the cancelled shield. A child
                # cancelled before its first step never starts a model/tool call.
                if _child is not None:
                    try:
                        await settle_task(_child)
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        logger.exception("subagent cleanup failed after cancellation")
                await settle_task(_log_start)
                await _finish("cancelled", error="parent task cancelled")

            await settle_task(asyncio.create_task(finish_cancelled()))
            raise
        except Exception as e:
            logger.error("call_subagent failed: agent=%s, error=%s", agent_id, e, exc_info=True)
            if _emit is not None:
                _emit({"sub_type": "error", "error": str(e)[:200]})
            await _finish("failed", error=str(e)[:200])
            return _text_chunk(f"子智能体「{agent_name}」执行出错：{str(e)[:200]}")

    toolkit.append(function_tool(call_subagent))
