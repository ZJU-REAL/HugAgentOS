"""Phase 2 of plan mode: run an approved plan's steps in order, each with its own agent."""

from __future__ import annotations

import asyncio
import logging
import os
import time as _time
from contextlib import aclosing
from typing import Any, AsyncIterator, Dict, List, Optional

from core.agent.assembly import AgentRequest, create_agent_executor
from core.agent.context.items import make_text_context_item
from core.agent.context.messages.live_input import (
    append_context_text,
    next_request_sequence,
    render_context_item,
)
from core.agent.mcp.cleanup import close_clients
from core.foundation.config.constants import DEFAULT_CHAT_MODEL_ALIAS
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.harness.constants import KIND_ATTACHMENT, KIND_REMINDER, POLICY_NEVER
from core.foundation.infra.concurrency.background import cancel_and_join
from core.foundation.infra.logging import LogContext
from core.foundation.infra.time import utc_now
from core.foundation.observability import log_context, log_writer
from orchestration.plans.mode import (
    _build_file_context,
    _prepare_history,
)
from orchestration.plans.progress import (
    PlanRun,
    StepRun,
    plan_snapshot,
    start_execution,
    step_inputs,
    update_plan,
    update_step,
)
from orchestration.plans.step_events import extract_reply_text, extract_step_tool_events
from orchestration.plans.step_prompt import (
    build_plan_header_lines,
    build_step_instruction,
)

logger = logging.getLogger(__name__)

_HEARTBEAT_S = 15


class _StepReplyError(RuntimeError):
    """A plan step's agent.reply failed; surfaces as a failed step."""


def _merge_enabled(
    global_list: Optional[List[str]], step_list: Optional[List[str]]
) -> Optional[List[str]]:
    if global_list is None:
        return list(step_list) if step_list else None
    return list(global_list)


async def _start_step(run: PlanRun, step: Any, header: tuple) -> StepRun:
    goal_lines, roadmap_lines = header
    instruction = build_step_instruction(
        step,
        run.summaries,
        goal_lines=goal_lines,
        roadmap_lines=roadmap_lines,
        previous_step_outputs=run.outputs,
    )
    started = _time.monotonic()
    log_id = await log_writer.start_subagent_log(
        {
            "subagent_name": f"plan_mode:step_{step.step_order}",
            "subagent_type": "plan_step",
            "subagent_id": step.step_id,
            "plan_id": run.plan_id,
            "step_id": step.step_id,
            "step_index": step.step_order,
            "step_title": step.title,
            "model": run.model_name,
            "parent_subagent_log_id": run.log_id,
            "input_messages": {
                "instruction": instruction,
                "expected_tools": step.expected_tools,
                "expected_skills": step.expected_skills,
            },
        }
    )
    return StepRun(run=run, step=step, instruction=instruction, log_id=log_id, started=started)


async def _build_step_agent(current: StepRun) -> tuple[Any, Any]:
    """The step's agent with the chat's history loaded, and the message to send it."""
    from core.agent.context.messages.history import session_to_msgs
    from core.foundation.harness.registry.capability_runtime import child_scope

    run, step = current.run, current.step
    mcp_ids = _merge_enabled(run.enabled_mcp_ids, step.expected_tools or [])
    skill_ids = _merge_enabled(run.enabled_skill_ids, step.expected_skills or [])
    agent_ids = _merge_enabled(run.enabled_agent_ids, step.expected_agents or [])
    agent_key = tuple(agent_ids) if agent_ids is not None else None
    visible_agents, current.ontology_runtime = await run_in_session(
        step_inputs,
        run.user_id,
        f"{run.plan.task_input}\n{current.instruction}",
        agent_ids,
        run.agents_by_ids.get(agent_key),
    )
    run.agents_by_ids[agent_key] = visible_agents
    logger.warning(
        "[plan-exec] step %d effective: mcp=%s skills=%s agents=%s",
        step.step_order,
        mcp_ids if mcp_ids is not None else "<all>",
        skill_ids if skill_ids is not None else "<all>",
        [a.get("agent_id") for a in visible_agents] if visible_agents else [],
    )
    agent, mcp_clients = await create_agent_executor(
        AgentRequest(
            run_id=run.run_id,
            capability_scope=child_scope("", "plan", run.plan_id, step.step_id),
            enabled_mcp_ids=mcp_ids,
            enabled_skill_ids=skill_ids,
            enabled_kb_ids=run.enabled_kb_ids,
            visible_subagents=visible_agents or None,
            current_user_id=run.user_id,
            model_name=run.model_name,
            chat_id=run.chat_id,
            max_iters=int(os.environ.get("PLAN_STEP_MAX_ITERS", "5")),
            project_ctx=run.project_ctx,
            automation_run=run.automation_run,
            ontology_runtime=current.ontology_runtime,
        )
    )
    # Owned by the plan from here on, so no later failure or cancel leaks them.
    run.mcp_clients.extend(mcp_clients)
    agent.state.context.extend(await run_db(session_to_msgs, run.history))
    if file_context := _build_file_context(run.uploaded_files):
        append_context_text(
            agent,
            file_context,
            kind=KIND_ATTACHMENT,
            origin="user:plan_step_files",
            trust="user",
            priority=650,
            token_budget=8_000,
        )
    sequence = next_request_sequence(agent.state.context)
    message = render_context_item(
        make_text_context_item(
            current.instruction,
            item_id=f"plan:step_instruction:{sequence}",
            kind=KIND_REMINDER,
            origin="harness:plan_step",
            trust="system",
            created_seq=sequence,
            priority=950,
            token_budget=8_000,
            truncation_policy=POLICY_NEVER,
        )
    )
    return agent, message


async def _heartbeats_until_done(
    run: PlanRun, reply_task: asyncio.Task
) -> AsyncIterator[Dict[str, Any]]:
    """Heartbeats while the step's agent works; sets ``run.cancelled`` when the user stops the plan.

    The reply never outlives this generator: whoever stops consuming it (a lost
    lease, a cancelled worker) also stops the agent's model calls.
    """
    try:
        while not reply_task.done():
            await asyncio.wait({reply_task}, timeout=_HEARTBEAT_S)
            if reply_task.done():
                break
            if await run.cancellation_requested():
                logger.warning("[plan-exec] cancel requested; cancelling the running step")
                run.cancelled = True
                break
            yield {"type": "heartbeat"}
    finally:
        await cancel_and_join(reply_task)


async def _review_step(current: StepRun) -> AsyncIterator[Dict[str, Any]]:
    """Run the ontology output review a step's activated policy asks for."""
    from core.ontology.review.output_review_state import requires_output_review

    if not current.text or not requires_output_review(current.ontology_runtime):
        return
    from core.ontology.review.reviewer import review_ontology_output

    run, step_id = current.run, current.step.step_id
    level = current.ontology_runtime.get("review_level", "checkpoint")
    yield {"type": "ontology_review", "status": "started", "level": level, "step_id": step_id}
    trace = [
        {
            "type": "tool_result",
            "tool_name": i.get("tool_name"),
            "tool_id": i.get("tool_id"),
            "result": i.get("result"),
        }
        for i in current.tool_calls
        if "result" in i
    ]
    review = await review_ontology_output(
        task=f"{run.plan.task_input}\n{current.instruction}",
        answer=current.text,
        runtime=current.ontology_runtime,
        trace=trace,
        citations=[],
        user_id=run.user_id,
        chat_id=run.chat_id,
        model_name=run.model_name,
    )
    current.text = review["answer"]
    yield {
        "type": "ontology_review",
        "status": "completed",
        "level": level,
        "verdict": review["verdict"],
        "step_id": step_id,
    }


async def _reply(current: StepRun, agent: Any, message: Any) -> AsyncIterator[Dict[str, Any]]:
    """Send the instruction and turn the agent's answer into the step's text and events."""
    run, step = current.run, current.step
    try:
        with log_context.subagent_scope(current.log_id, source="subagent"):
            reply_task = asyncio.create_task(agent.reply(inputs=message))
        async with aclosing(_heartbeats_until_done(run, reply_task)) as heartbeats:
            async for event in heartbeats:
                yield event
        if run.cancelled:
            return
        reply = reply_task.result()
        for event in extract_step_tool_events(
            list(agent.state.context),
            step_id=step.step_id,
            user_id=run.user_id,
            chat_id=run.chat_id,
            step_subagent_log_id=current.log_id,
            step_tool_calls=current.tool_calls,
        ):
            yield event
        current.text = extract_reply_text(reply)
        async with aclosing(_review_step(current)) as review:
            async for event in review:
                yield event
        yield {"type": "plan_step_progress", "step_id": step.step_id, "delta": current.text}
    except asyncio.TimeoutError:
        current.text = "步骤执行被取消"
        logger.warning("[plan-exec] Step %d cancelled", step.step_order)
    except Exception as exc:
        err_repr = f"{type(exc).__name__}: {exc}".strip(": ")
        current.text = f"执行出错: {err_repr or type(exc).__name__}"
        logger.warning(
            "[plan-exec] Step %d reply error (%s)", step.step_order, err_repr, exc_info=True
        )
        raise _StepReplyError(current.text) from exc


async def _run_step(run: PlanRun, step: Any, header: tuple) -> AsyncIterator[Dict[str, Any]]:
    yield {
        "type": "plan_step_start",
        "step_id": step.step_id,
        "step_order": step.step_order,
        "title": step.title,
    }
    yield {"type": "heartbeat"}
    await run_in_session(update_step, step.step_id, status="running", started_at=utc_now())
    current = await _start_step(run, step, header)
    try:
        agent, message = await _build_step_agent(current)
        yield {"type": "plan_step_progress", "step_id": step.step_id, "delta": "正在执行...\n"}
        async with aclosing(_reply(current, agent, message)) as events:
            async for event in events:
                yield event
        if run.cancelled:
            yield await current.cancel()
            return
        logger.warning("[plan-exec] Step %d done, text len=%d", step.step_order, len(current.text))
        yield await current.succeed()
    except Exception as exc:
        logger.exception("Step %s failed", step.step_id)
        for event in await current.fail(str(exc)):
            yield event


async def _start_plan(run: PlanRun, session_messages: List[Dict[str, Any]]) -> None:
    run.project_ctx, run.enabled_skill_ids, run.enabled_mcp_ids = await run_in_session(
        start_execution,
        run.plan_id,
        run.user_id,
        run.chat_id,
        run.enabled_skill_ids,
        run.enabled_mcp_ids,
    )
    run.started = _time.monotonic()
    run.log_id = await log_writer.start_subagent_log(
        {
            "subagent_name": "plan_mode",
            "subagent_type": "plan_mode",
            "subagent_id": run.plan_id,
            "plan_id": run.plan_id,
            "model": run.model_name,
            "step_title": run.plan.title,
            "input_messages": {
                "task_input": run.plan.task_input,
                "total_steps": run.plan.total_steps,
                "enabled_mcp_ids": run.enabled_mcp_ids,
                "enabled_skill_ids": run.enabled_skill_ids,
                "enabled_agent_ids": run.enabled_agent_ids,
            },
        }
    )
    run.history = await _prepare_history(session_messages, run.model_name)
    logger.warning(
        "[plan-exec] prepared %d history msgs from %d session msgs",
        len(run.history),
        len(session_messages),
    )


async def _finish_plan(run: PlanRun) -> AsyncIterator[Dict[str, Any]]:
    total = run.plan.total_steps
    logger.warning("[plan-exec] === All steps done. completed=%d/%d ===", run.completed, total)
    status = "cancelled" if run.cancelled else ("completed" if run.completed == total else "failed")
    summary = f"共 {total} 个步骤，完成 {run.completed} 个"
    await run_in_session(
        update_plan,
        run.plan_id,
        status=status,
        completed_steps=run.completed,
        result_summary=run.last_text[:2000] if run.last_text else summary,
    )
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "llm_call_count": 0}
    yield {
        "type": "plan_complete",
        "plan_id": run.plan_id,
        "status": status,
        "summary": summary,
        "result_text": run.last_text,
        "completed_steps": run.completed,
        "total_steps": total,
        "usage": usage,
    }
    await log_writer.finish_subagent_log(
        run.log_id,
        status="success" if status == "completed" else status,
        output_content=run.last_text or summary,
        intermediate_steps=run.summaries,
        token_usage=usage,
        tool_calls_count=run.tool_count,
        duration_ms=int((_time.monotonic() - run.started) * 1000),
    )


async def _run_plan(run: PlanRun) -> AsyncIterator[Dict[str, Any]]:
    header = build_plan_header_lines(run.plan)
    try:
        for index, step in enumerate(run.plan.steps):
            logger.warning(
                "[plan-exec] === Step %d/%d: %s ===", index + 1, len(run.plan.steps), step.title
            )
            if await run.should_stop():
                run.cancelled = True
                await run_in_session(update_step, step.step_id, status="skipped")
                continue
            async with aclosing(_run_step(run, step, header)) as events:
                async for event in events:
                    yield event
        async with aclosing(_finish_plan(run)) as events:
            async for event in events:
                yield event
    except Exception as exc:
        logger.exception("Plan execution failed")
        await run_in_session(update_plan, run.plan_id, status="failed", result_summary=str(exc))
        await log_writer.finish_subagent_log(
            run.log_id,
            status="failed",
            error_message=str(exc),
            duration_ms=int((_time.monotonic() - run.started) * 1000),
        )
        yield {"type": "plan_error", "plan_id": run.plan_id, "error": str(exc)}
    finally:
        try:
            await close_clients(run.mcp_clients)
        except Exception as exc:  # noqa: BLE001
            logger.debug("plan_mode: MCP client close failed (%s)", exc)
        run.mcp_clients.clear()


async def astream_execute_plan(
    plan_id: str,
    user_id: str,
    model_name: str = DEFAULT_CHAT_MODEL_ALIAS,
    enabled_mcp_ids: Optional[List[str]] = None,
    enabled_skill_ids: Optional[List[str]] = None,
    enabled_kb_ids: Optional[List[str]] = None,
    enabled_agent_ids: Optional[List[str]] = None,
    session_messages: Optional[List[Dict[str, Any]]] = None,
    uploaded_files: Optional[List[Dict[str, Any]]] = None,
    chat_id: Optional[str] = None,
    run_id: Optional[str] = None,
    automation_run: bool = False,
) -> AsyncIterator[Dict[str, Any]]:
    """Phase 2: Execute a plan step by step."""
    logger.warning("[plan-exec] astream_execute_plan called for plan_id=%s", plan_id)
    plan = await run_in_session(plan_snapshot, plan_id, user_id)
    if not plan:
        yield {"type": "plan_error", "plan_id": plan_id, "error": "计划不存在"}
        return
    logger.warning("[plan-exec] plan status=%s, steps=%d", plan.status, len(plan.steps))
    if plan.status not in ("approved", "running"):
        yield {
            "type": "plan_error",
            "plan_id": plan_id,
            "error": f"计划状态 '{plan.status}' 不可执行",
        }
        return

    plan_meta: Dict[str, Any] = plan.extra_data if isinstance(plan.extra_data, dict) else {}
    run = PlanRun(
        plan=plan,
        plan_id=plan_id,
        user_id=user_id,
        chat_id=chat_id or plan_meta.get("chat_id") or None,
        run_id=run_id,
        model_name=model_name,
        automation_run=automation_run,
        uploaded_files=uploaded_files or plan_meta.get("uploaded_files") or [],
        enabled_mcp_ids=enabled_mcp_ids,
        enabled_skill_ids=enabled_skill_ids,
        enabled_kb_ids=enabled_kb_ids,
        enabled_agent_ids=enabled_agent_ids,
    )
    log_scope = LogContext(user_id=user_id or None, chat_id=plan_meta.get("chat_id"))
    log_scope.__enter__()
    try:
        await _start_plan(run, session_messages or [])
        async with aclosing(_run_plan(run)) as events:
            async for event in events:
                yield event
    finally:
        try:
            log_scope.__exit__(None, None, None)
        except Exception:
            pass
