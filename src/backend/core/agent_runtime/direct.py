"""Coordinate the direct agent lifecycle."""

from __future__ import annotations

import asyncio
import logging
import time as _time
import traceback
import uuid
from contextlib import aclosing as _aclosing
from typing import Any, AsyncIterator, Dict, List, Optional

import core.agent_runtime.integrations.ontology_evidence as ontology_evidence
import core.agent_runtime.targets as targets
import core.capabilities.catalog.resolver as catalog_resolver
from core.agent_runtime import prepare_direct, stream_direct, turn_resources
from core.agent_runtime._turn_common import (
    build_meta_event,
    init_turn_memory_and_state,
    run_ontology_review_phase,
    teardown_turn_resources,
)
from core.agent_runtime.direct_state import DirectTurn
from core.agent_runtime.integrations import post_turn
from core.db.threads import run_db
from core.harness.hooks import find_hook_paused
from core.infra.task_lifecycle import settle_task
from core.ontology import runtime_pack
from core.runs.tool_effects import errors
from core.llm.factory.turn_inputs import TurnInputs

logger = logging.getLogger(__name__)


async def _astream_subagent_direct(
    *,
    agent_id: str,
    session_messages: List[Dict[str, Any]],
    user_message: str,
    context: Dict[str, Any],
) -> AsyncIterator[Dict[str, Any]]:
    """Stream a direct conversation with a user-created sub-agent."""
    turn = DirectTurn(context=context, session_messages=session_messages)
    from core.harness import log_writer
    from core.harness.registry.evaluation import apply_evaluation_scope
    from core.llm.api_runtime.agent import apply_api_scope

    turn.context = apply_evaluation_scope(apply_api_scope(turn.context))
    turn.wf_start = _time.monotonic()
    turn.user_agent = await run_db(
        targets._load_direct_user_agent,
        agent_id,
        str(turn.context.get("user_id", "")),
        {
            "enabled_skill_ids": catalog_resolver.enabled_skill_ids_from_context(turn.context) or [],
            "enabled_mcp_ids": catalog_resolver.enabled_mcp_ids_from_context(turn.context) or [],
            "enabled_kb_ids": catalog_resolver.enabled_kb_ids_from_context(turn.context) or [],
            "sandbox_tools_enabled": bool(turn.context.get("sandbox_tools_enabled", False)),
            "code_capability_enabled": bool(turn.context.get("code_capability_enabled", False)),
        },
    )

    _direct_log_started = _time.monotonic()
    turn.direct_tool_count = 0
    turn.direct_skill_count = 0
    _direct_log_finished = False
    _is_call_subagent_dispatch = turn.context.get("direct_agent_source") == "explicit_command_tool"
    turn.direct_log_id = uuid.uuid4().hex
    _direct_finish_task = None
    _direct_start_task = asyncio.create_task(
        log_writer.start_subagent_log(
            {
                "id": turn.direct_log_id,
                "user_id": str(turn.context.get("user_id", "")) or None,
                "chat_id": turn.context.get("chat_id"),
                "subagent_name": turn.user_agent.name,
                "subagent_type": (
                    "user_agent" if _is_call_subagent_dispatch else "user_agent_direct"
                ),
                "subagent_id": agent_id,
                "input_messages": {
                    "task": user_message,
                    "invocation": (
                        "call_subagent"
                        if _is_call_subagent_dispatch
                        else turn.context.get("direct_agent_source") or "dedicated_chat"
                    ),
                },
            }
        )
    )

    async def _finish_direct_log(
        status: str,
        *,
        output: str = "",
        error: Optional[str] = None,
        usage: Optional[Dict[str, int]] = None,
    ) -> None:
        nonlocal _direct_log_finished, _direct_finish_task

        async def record():
            await _direct_start_task
            await log_writer.finish_subagent_log(
                turn.direct_log_id,
                status=status,
                output_content=output or None,
                token_usage=usage,
                tool_calls_count=turn.direct_tool_count,
                skill_calls_count=turn.direct_skill_count,
                error_message=error,
                duration_ms=int((_time.monotonic() - _direct_log_started) * 1000),
            )

        if _direct_finish_task is None:
            _direct_finish_task = asyncio.create_task(record())
        try:
            await asyncio.shield(_direct_finish_task)
            _direct_log_finished = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _direct_log_finished = True
            logger.debug("direct subagent log finish failed: %s", exc)

    _direct_exit_status = "cancelled"
    _direct_exit_error: Optional[str] = None
    try:
        await asyncio.shield(_direct_start_task)
        turn.ontology_runtime = turn.context.get("ontology_runtime")
        if not isinstance(turn.ontology_runtime, dict):
            turn.ontology_runtime = {}
            turn.context["ontology_runtime"] = turn.ontology_runtime
        activations = runtime_pack.activate_runtime_for_asset(
            turn.ontology_runtime,
            kind="subagent",
            asset_id=agent_id,
            tags=list((turn.user_agent.extra_config or {}).get("ontology_tags") or []),
        )
        if activations:
            await asyncio.to_thread(
                ontology_evidence._record_ontology_activations,
                activations,
                turn.ontology_runtime,
                turn.context,
            )

        _mem0_chat_id, _mem0_scope_user_id, _mem0_write_enabled = await init_turn_memory_and_state(
            turn,
            user_message=user_message,
            turn_inputs=TurnInputs(),
            log_tag="subagent",
            extra_log=f" agent={agent_id}",
        )
        warnings: List[str] = []

        try:
            async with _aclosing(prepare_direct.prepare_direct(turn)) as phase:
                async for event in phase:
                    yield event
            async with _aclosing(stream_direct.stream_direct(turn)) as phase:
                async for event in phase:
                    yield event
        except Exception as e:
            logger.error("subagent_stream_error: %s\n%s", e, traceback.format_exc())
            warnings.append(f"Streaming error: {str(e)[:200]}")

            unknown_outcome = errors.find_tool_outcome_unknown(e)
            if unknown_outcome is not None:
                await turn_resources.close_turn(turn)
                await _finish_direct_log("failed", error=str(unknown_outcome)[:200])
                if unknown_outcome is e:
                    raise
                raise unknown_outcome from e

            if not turn.full_response or find_hook_paused(e) is not None:
                await turn_resources.close_turn(turn)
                await _finish_direct_log("failed", error=str(e)[:200])
                raise

        def _add_repair_tools(count: int) -> None:
            turn.direct_tool_count += count

        async for review_event in run_ontology_review_phase(
            turn,
            user_message=user_message,
            subagent_log_id=turn.direct_log_id,
            on_repair_tools=_add_repair_tools,
        ):
            yield review_event

        _direct_usage = await turn.streaming_agent.aget_usage()
        _direct_context_usage = turn.streaming_agent.get_context_usage(_direct_usage)
        turn_resources.close_turn_in_background(turn)
        await _finish_direct_log("success", output=turn.full_response, usage=_direct_usage)
        yield build_meta_event(
            turn,
            route=f"subagent:{agent_id}",
            warnings=warnings,
            usage=_direct_usage,
            context_usage=_direct_context_usage,
            mem0_write_enabled=_mem0_write_enabled,
        )

        await post_turn.finish(
            context=turn.context,
            user_message=user_message,
            full_response=turn.full_response,
            agent=turn.streaming_agent,
            memory_task=turn.session_memory.retrieval_task,
            memory_user_id=turn.memory_user_id,
            workspace_id=turn.memory_workspace_id,
            chat_id=_mem0_chat_id,
            scope_user_id=_mem0_scope_user_id,
            write_enabled=_mem0_write_enabled,
            assemble_episode=not turn.context.get("agent_api_scope")
            and not turn.context.get("evaluation_session"),
        )
    except BaseException as exc:
        if not isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
            _direct_exit_status = "failed"
            _direct_exit_error = str(exc)[:200]
        raise
    finally:
        try:
            await teardown_turn_resources(turn, direct_stream=turn.direct_stream)
        finally:
            if not _direct_log_finished:
                await settle_task(
                    asyncio.create_task(
                        _finish_direct_log(_direct_exit_status, error=_direct_exit_error)
                    )
                )
