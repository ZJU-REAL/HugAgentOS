"""Save the current assistant message: checkpoints while it streams, and its final form.

A checkpoint goes through :mod:`inflight_draft`, which writes only what changed. The final
write of every ending goes through :func:`upsert_assistant`.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from core.agent.context.model_steps import canonical_steps
from core.chat.context import now_iso
from core.chat.messages import rendering
from core.chat.modes.router import route_metadata
from core.chat.worker.reply import inflight_draft
from core.foundation.infra.logging import get_logger

if TYPE_CHECKING:
    from core.chat.worker.turn_state import TurnState

logger = get_logger(__name__)


def flush_thinking(turn: TurnState) -> None:
    if not turn.thinking_parts:
        return
    block = "".join(turn.thinking_parts)
    turn.thinking_parts.clear()
    # 结构化 reasoning 的尾部增量可能在正文已开始后才到达（正文首 token
    # 已出、思考收尾的"。"后到）。实时侧把它并回前一个思考块
    # （appendThinkingContentBeforeTrailingText），落库遵循同一规则——
    # 否则思考块会把正文句子从中间切开，刷新后与实时展示不一致。
    if turn.round_block is not None:
        turn.round_block["content"] += block
        return
    turn.round_block = {"content": block}
    turn.thinking_log.append(turn.round_block)
    turn.segments.add_thinking(len(turn.thinking_log) - 1)


def stored_thinking(turn: TurnState) -> Optional[List[Dict[str, Any]]]:
    blocks = [b for b in turn.thinking_log if b.get("content")]
    return blocks or None


def stored_steps(turn: TurnState) -> Optional[List[Dict[str, Any]]]:
    """The turn's record in its stored shape (every call answered at its boundary)."""
    return canonical_steps(turn.model_steps) or None


def upsert_assistant(chat_service, turn: TurnState, *, model_steps, **more: Any) -> None:
    """Write the turn's current assistant segment in the caller's transaction."""
    chat_service.upsert_message(
        chat_id=turn.chat_id,
        role="assistant",
        content=turn.full_response,
        model=turn.model_name,
        thinking=stored_thinking(turn),
        tool_calls=turn.tool_calls_log or None,
        model_steps=model_steps,
        message_id=turn.current_message_id,
        chat_seq=turn.current_chat_seq,
        commit=False,
        **more,
    )


def shows_markdown(text: str) -> bool:
    """The markdown check for a segment cut short: line breaks, code fences and bold only."""
    return "\n" in text or "```" in text or "**" in text


def model_facts(turn: TurnState) -> Dict[str, Any]:
    """Which provider and which routed mode answered, for the message's ``extra_data``."""
    facts: Dict[str, Any] = {}
    if turn.context.get("model_provider_id"):
        facts["model_provider_id"] = turn.context["model_provider_id"]
    route = route_metadata(turn.context)
    if route is not None:
        # 下一轮智能路由从这里读「当前模式」；刷新历史后前端也据此知道本轮走了哪个模式。
        facts["intent_route"] = route
    return facts


def turn_extra(turn: TurnState, **more: Any) -> Dict[str, Any]:
    """The facts every stored assistant segment carries; *more* adds to them or replaces them."""
    return {
        "timestamp": now_iso(),
        "message_id": turn.current_message_id,
        "run_id": turn.run_id,
        "is_markdown": rendering.looks_markdown(turn.full_response),
        **more,
    }


async def flush_inflight(turn: TurnState) -> bool:
    """Write what changed in the turn's in-flight row since the last write; wait for it to land.

    The caller holds ``turn.state_lock`` (the chunk loop holds it for every
    chunk), so the captured state and its event offset describe the same moment.
    """
    write = await _capture(turn)
    return True if write is None else await _land(turn, write)


async def _capture(turn: TurnState) -> Optional[inflight_draft.InflightWrite]:
    flush_thinking(turn)
    if not turn.has_output:
        return None
    return await turn.draft.capture(turn, stored_thinking(turn))


async def _land(turn: TurnState, write: inflight_draft.InflightWrite) -> bool:
    """Apply a captured write. Writes land one at a time, in capture order."""
    async with turn.draft.landing:
        try:
            owned = await asyncio.to_thread(
                inflight_draft.land, turn.run_id, turn.owner, turn.draft, write
            )
        except Exception:  # noqa: BLE001 - a missed checkpoint must not fail the run
            logger.warning("chat_run_inflight_persist_failed", run_id=turn.run_id, exc_info=True)
            turn.draft.restore(write)  # The periodic checkpoint retries it.
            return False
        if not owned:
            logger.warning("chat_run_inflight_fenced", run_id=turn.run_id, owner=turn.owner)
            turn.draft.restore(write)
            return False
        turn.draft.landed(write)
        return True


async def flush_pending(turn: TurnState) -> None:
    """Write whatever changed since the last write, from outside the chunk loop.

    The state lock is held only while the write is captured, so the stream
    keeps flowing while it lands. Capture order is landing order: the lock is
    released and the landing queue joined with no suspension in between.
    """
    if not turn.draft.dirty:
        return
    async with turn.state_lock:
        write = await _capture(turn)
    if write is not None:
        await _land(turn, write)


async def checkpoint_loop(turn: TurnState) -> None:
    while True:
        await asyncio.sleep(turn.checkpoint_interval_s)
        await flush_pending(turn)
