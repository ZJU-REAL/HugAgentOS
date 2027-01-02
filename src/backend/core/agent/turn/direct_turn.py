"""A chat turn with one sub-agent, addressed directly: the main turn's stages, one audit log row.

Compared with ``main_turn`` there is nothing to route and no plan, and what the agent may use
is its own definition.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import aclosing
from typing import Any, AsyncIterator, Dict, List, Optional

import core.agent.turn.answer_review.evidence as ontology_evidence
import core.agent.turn.preparation.targets as targets
from core.agent.turn.answer_review.review import review_turn_answer
from core.agent.turn.memory.session import add_identity_and_memory
from core.agent.turn.phases import meta_event, open_turn, run_agent, run_turn
from core.agent.turn.preparation.turn_agent import assemble_agent, turn_request
from core.agent.turn.state import DirectTurn
from core.agent.turn.wrap_up import post_turn, turn_resources
from core.foundation.db.threads import run_db
from core.foundation.infra.concurrency.background import settle_task
from core.foundation.observability import log_writer
from core.ontology.enforcement import runtime_pack

logger = logging.getLogger(__name__)


class _SubagentLog:
    """The audit log row of one directly addressed sub-agent run, opened once and closed once."""

    def __init__(self, turn: DirectTurn) -> None:
        self._turn = turn
        self._started = time.monotonic()
        self._finish_task: Optional[asyncio.Task] = None
        self.finished = False
        context = turn.context
        self._start_task = asyncio.create_task(
            log_writer.start_subagent_log(
                {
                    "id": turn.subagent_log_id,
                    "user_id": str(context.get("user_id", "")) or None,
                    "chat_id": context.get("chat_id"),
                    "subagent_name": turn.user_agent.name,
                    "subagent_type": "user_agent_direct",
                    "subagent_id": turn.agent_id,
                    "input_messages": {
                        "task": turn.user_message,
                        "invocation": context.get("direct_agent_source") or "dedicated_chat",
                    },
                }
            )
        )

    async def opened(self) -> None:
        await asyncio.shield(self._start_task)

    async def finish(
        self, status: str, *, error: Optional[str] = None, usage: Optional[Dict[str, int]] = None
    ) -> None:
        """Close the row. The first call decides what it says; a cancelled caller may call again."""
        if self._finish_task is None:
            self._finish_task = asyncio.create_task(self._record(status, error, usage))
        try:
            await asyncio.shield(self._finish_task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("direct subagent log finish failed: %s", exc)
        self.finished = True

    async def _record(self, status: str, error: Optional[str], usage: Any) -> None:
        await self._start_task
        turn = self._turn
        await log_writer.finish_subagent_log(
            turn.subagent_log_id,
            status=status,
            output_content=(turn.full_response or None) if status == "success" else None,
            token_usage=usage,
            tool_calls_count=turn.tool_count,
            skill_calls_count=turn.skill_count,
            error_message=error,
            duration_ms=int((time.monotonic() - self._started) * 1000),
        )


async def astream_subagent_direct(
    *,
    agent_id: str,
    session_messages: List[Dict[str, Any]],
    user_message: str,
    context: Dict[str, Any],
) -> AsyncIterator[Dict[str, Any]]:
    """The events of one turn; ``context`` is already confined to the run's scope."""
    turn = DirectTurn(
        context=context,
        session_messages=session_messages,
        user_message=user_message,
        subagent_log_id=uuid.uuid4().hex,
        agent_id=agent_id,
    )
    turn.user_agent = await run_db(
        targets.load_direct_user_agent,
        agent_id,
        str(context.get("user_id", "")),
        {
            **targets.enabled_capability_ids(context),
            "sandbox_tools_enabled": bool(context.get("sandbox_tools_enabled", False)),
            "code_capability_enabled": bool(context.get("code_capability_enabled", False)),
        },
    )
    log = _SubagentLog(turn)
    stages = run_agent(turn, _prepare(turn, log)), review_turn_answer(turn), _wrap_up(turn, log)
    status, error = "cancelled", None
    try:
        async with aclosing(run_turn(turn, *stages)) as events:
            async for event in events:
                yield event
    except (asyncio.CancelledError, GeneratorExit):
        raise
    except BaseException as exc:
        status, error = "failed", str(exc)[:200]
        raise
    finally:
        if not log.finished:
            await settle_task(asyncio.create_task(log.finish(status, error=error)))


async def _prepare(turn: DirectTurn, log: _SubagentLog) -> AsyncIterator[Dict[str, Any]]:
    """Build the sub-agent and the conversation it answers."""
    started = time.monotonic()
    await log.opened()
    runtime = turn.bind_ontology_runtime()
    activations = runtime_pack.activate_runtime_for_asset(
        runtime,
        kind="subagent",
        asset_id=turn.agent_id,
        tags=list((turn.user_agent.extra_config or {}).get("ontology_tags") or []),
    )
    if activations:
        await asyncio.to_thread(
            ontology_evidence.record_ontology_activations, activations, runtime, turn.context
        )
    yield {"type": "thinking", "message": "正在连接子智能体..."}
    for event in turn.take_ontology_events():
        yield event

    await open_turn(turn, log_tag="subagent", log_detail=f" agent={turn.agent_id}")
    context = turn.context
    # The sub-agent's own capability lists come from its definition.
    await assemble_agent(
        turn,
        turn_request(
            turn, agent_api_scope=context.get("agent_api_scope"), user_agent=turn.user_agent
        ),
    )
    logger.info("[subagent] agent created in %.0fms", (time.monotonic() - started) * 1000)
    await add_identity_and_memory(
        turn,
        skip_identity=bool(context.get("agent_api_scope") or context.get("evaluation_session")),
    )


async def _wrap_up(turn: DirectTurn, log: _SubagentLog) -> AsyncIterator[Dict[str, Any]]:
    turn_resources.close_turn_in_background(turn)
    usage = await turn.streaming_agent.aget_usage()
    await log.finish("success", usage=usage)
    yield meta_event(turn, route=f"subagent:{turn.agent_id}", usage=usage)
    await post_turn.finish(turn)
