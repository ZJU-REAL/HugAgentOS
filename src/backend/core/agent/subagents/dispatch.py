"""``call_subagent``: the parent's side of handing a task to a sub-agent.

Each sub-agent runs as its own task on the parent's event loop, started from an
empty ContextVar context (see ``execution.run_subagent``). At most
``SUBAGENT_MAX_CONCURRENT`` of them run at once per event loop; further
dispatches wait for a slot.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.constants import SUBAGENT_MAX_CONCURRENT
from core.agent.context.messages.history import extract_messages_from_context
from core.agent.loop import pinned_files
from core.agent.subagents import sessions as subagent_sessions
from core.agent.subagents import stream as subagent_stream
from core.agent.subagents.dispatch_log import DispatchLog
from core.agent.subagents.execution import SubagentResult, SubagentTask, run_subagent
from core.agent.tools.results import text_result
from core.foundation.harness import run_overrides
from core.foundation.harness.capability_errors import IntegrityFailed
from core.foundation.harness.registry.capability_runtime import child_scope
from core.foundation.harness.registry.run_capabilities import has_run_capabilities
from core.foundation.harness.tool_call_context import CURRENT_TOOL_CALL_ID
from core.foundation.infra.concurrency.background import settle_task
from core.foundation.infra.concurrency.loop_local import loop_local

logger = logging.getLogger(__name__)


# One gate per event loop: an asyncio.Semaphore binds to the loop it first
# waits on, and tests or worker threads may dispatch from loops of their own.
_concurrency_gates = loop_local(lambda: asyncio.Semaphore(SUBAGENT_MAX_CONCURRENT))


async def _run_bounded(work: SubagentTask) -> SubagentResult:
    """Run one sub-agent once a slot is free. Children never dispatch sub-agents
    themselves (their executor gets no ``call_subagent``), so a held slot never
    waits on another one."""
    async with _concurrency_gates.get():
        return await run_subagent(work)


def _child_capability_runtime(
    parent_runtime: Optional[Dict[str, Any]], agent_id: str
) -> Dict[str, Any]:
    runtime = dict(parent_runtime or {})
    if runtime.get("run_id") and has_run_capabilities():
        runtime["capability_scope"] = child_scope(
            str(runtime.get("capability_scope") or ""),
            "subagent",
            CURRENT_TOOL_CALL_ID.get(""),
            agent_id,
        )
    return runtime


def _repin(files: List[Dict[str, Any]]) -> None:
    """The sub-agent has its own workspace ContextVar; re-pin its files here or the
    main conversation's wrap-up never sees them."""
    if not files:
        return
    try:
        for item in files:
            fields = ("file_id", "name", "mime_type", "size", "url")
            pinned_files.pin(**{key: item.get(key) for key in fields})
        pinned_files.mark_active()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[subagent_tool] re-pin subagent files failed: %s", exc)


@dataclass(frozen=True)
class SubagentDispatcher:
    """Hands work from one agent's run to the sub-agents its user may use."""

    agents: Dict[str, Dict[str, Any]]
    user_id: str
    chat_id: Optional[str] = None
    # {"agent": the parent agent}, filled in once it exists.
    agent_ref: Optional[Dict[str, Any]] = None
    parent_runtime: Optional[Dict[str, Any]] = None

    async def call(
        self, agent_id: str, task: str, context_summary: str, resume_session_id: str
    ) -> ToolChunk:
        """Refuse what cannot be dispatched; otherwise run the child and report its answer."""
        if agent_id not in self.agents:
            return text_result(f"错误：子智能体 {agent_id} 不存在或无权访问。请检查 ID 是否正确。")
        info = self.agents[agent_id]
        name = info.get("name", agent_id)
        extra = info.get("extra_config") or {}

        resumed = None
        if handle := (resume_session_id or "").strip():
            resumed = await subagent_sessions.load(
                handle=handle, agent_id=agent_id, user_id=self.user_id
            )
            if resumed is None:
                return text_result(
                    f"续跑句柄 {handle} 已失效或不属于子智能体「{name}」。"
                    "请去掉 resume_session_id 重新分派，并在 task 里补上必要背景。"
                )
        shares_context = not resumed and extra.get("shared_context", False)
        context = {
            "shared_messages": self._parent_messages(name) if shares_context else None,
            "resume_messages": resumed,
        }

        streaming = bool(self.chat_id) and subagent_stream.is_active(self.chat_id)
        log = DispatchLog(self.chat_id, agent_id, name, streaming)
        role = extra.get("builtin_role")
        given = {"task": task, "context_summary": context_summary, "resume_session_id": handle}
        log.open(
            {
                "subagent_name": name,
                "subagent_type": f"builtin_{role}" if role else "user_agent",
                "subagent_id": agent_id,
                "input_messages": given,
            }
        )
        return await self._run_child(log, handle, task, context_summary, context)

    async def _run_child(
        self, log: DispatchLog, handle: str, task: str, summary: str, context: Dict[str, Any]
    ) -> ToolChunk:
        """Start the child, wait for it and report; every way out closes the log."""
        agent_id, name = log.agent_id, log.agent_name
        child: Optional[asyncio.Task] = None
        try:
            await log.opened()
            work = SubagentTask(
                agent_id=agent_id,
                agent_name=name,
                task=task,
                context_summary=summary,
                user_id=self.user_id,
                emit=log.emit if log.streaming else None,
                ontology_runtime=self._ontology_runtime(),
                parent_runtime=_child_capability_runtime(self.parent_runtime, agent_id),
                **context,
            )
            # An empty context, as a fresh thread would have: nothing of this run's
            # context (tool-call id, workspace, run bindings) but its overrides reaches the child. It
            # waits for a concurrency slot inside its own task, so cancelling it
            # while it waits drops it before it starts.
            child = asyncio.get_running_loop().create_task(
                _run_bounded(work),
                name=f"subagent:{agent_id}",
                context=run_overrides.child_context(),
            )
            return await self._report(work, await asyncio.shield(child), log, handle)
        except asyncio.CancelledError:
            if child is not None:
                child.cancel()
            await settle_task(asyncio.create_task(log.close_cancelled(child)))
            raise
        except IntegrityFailed:
            await log.close("failed", error="missing durable capability scope")
            return text_result("子智能体缺少可恢复的持久工具调用身份，已拒绝执行。", state="error")
        except Exception as e:
            logger.error("call_subagent failed: agent=%s, error=%s", agent_id, e, exc_info=True)
            reason = str(e)[:200]
            log.emit({"sub_type": "error", "error": reason})
            await log.close("failed", error=reason)
            return text_result(f"子智能体「{name}」执行出错：{reason}")

    def _ontology_runtime(self) -> Optional[Dict[str, Any]]:
        """The parent's own governance record, not a copy: a shallow copy would let the child
        update nested lists while losing scalar changes such as an escalated review_level."""
        parent = (self.agent_ref or {}).get("agent")
        runtime = getattr(parent.state, "ontology_runtime", None) if parent else None
        return runtime if isinstance(runtime, dict) else None

    def _parent_messages(self, name: str) -> Optional[List[Dict[str, Any]]]:
        """The parent's own context, for a sub-agent set up to inherit it."""
        parent = (self.agent_ref or {}).get("agent")
        if not parent:
            return None
        try:
            messages = extract_messages_from_context(parent.state.context)
        except Exception as exc:
            logger.warning("[subagent_tool] shared_context extraction failed: %s", exc)
            return None
        logger.info(
            "[subagent_tool] shared_context enabled for agent=%s, messages=%d", name, len(messages)
        )
        return messages

    async def _report(
        self, work: SubagentTask, result: SubagentResult, log: DispatchLog, handle: str
    ) -> ToolChunk:
        """Take over the child's files, keep its context for a follow-up and answer the model."""
        _repin(result.pinned)
        name, text = work.agent_name, result.text
        if not result.ok:
            await log.close("failed", output=text, error=text)
            return text_result(f"子智能体「{name}」执行出错：{text}")
        logger.info(
            "[subagent_tool] call_subagent completed: agent=%s, task_len=%d, response_len=%d",
            name,
            len(work.task),
            len(text),
        )
        handle = handle or subagent_sessions.new_handle()
        saved = await subagent_sessions.save(
            handle=handle,
            agent_id=work.agent_id,
            user_id=self.user_id,
            chat_id=self.chat_id,
            messages=result.messages,
        )
        await log.close("success", output=text)
        note = (
            f"\n\n（续跑句柄：{handle}。需要该子智能体在此基础上继续时，把 resume_session_id 设为它。）"
            if saved
            else ""
        )
        return text_result(f"【{name}】的回复：\n\n{text}{note}")


def register_call_subagent(toolkit: Toolkit, dispatcher: SubagentDispatcher) -> None:
    """Register the call_subagent tool into the main agent's toolkit."""

    async def call_subagent(
        agent_id: str,
        task: str,
        context_summary: str = "",
        resume_session_id: str = "",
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
        return await dispatcher.call(agent_id, task, context_summary, resume_session_id)

    toolkit.append(function_tool(call_subagent))
