"""Checkpoint visible turn output and preserve partial output on cancellation."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

import core.chat.message_parser as message_parser
import core.chat.runtime.inflight_draft as inflight_draft
import core.db.engine as engine
import core.llm.runtime.model_steps as model_steps
import core.chat.service as services_ChatService_module
from core.chat.context import now_iso
from core.chat.mode_router import route_metadata
from core.infra.logging import get_logger
from core.llm.runtime import workspace as _workspace_mod
from core.files.artifacts.service import persist_artifacts as _persist_artifacts

logger = get_logger(__name__)


def _flush_thinking(turn) -> None:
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


def _thinking_payload(turn) -> Optional[List[Dict[str, Any]]]:
    blocks = [b for b in turn.thinking_log if b.get("content")]
    return blocks or None


def _model_steps_payload(turn) -> Optional[List[Dict[str, Any]]]:
    """The turn's record in its stored shape (every call answered at its boundary)."""
    return model_steps.canonical_steps(turn.model_steps) or None


def _upsert_assistant(chat_service, turn, *, model_steps, **more: Any) -> None:
    """Write the turn's current assistant segment in the caller's transaction."""
    chat_service.upsert_message(
        chat_id=turn.chat_id,
        role="assistant",
        content=turn.full_response,
        model=turn.model_name,
        thinking=_thinking_payload(turn),
        tool_calls=turn.tool_calls_log or None,
        model_steps=model_steps,
        message_id=turn.current_message_id,
        chat_seq=turn.current_chat_seq,
        commit=False,
        **more,
    )


def _turn_extra(turn, **more: Any) -> Dict[str, Any]:
    return {
        "timestamp": now_iso(),
        "message_id": turn.current_message_id,
        "run_id": turn.run_id,
        "is_markdown": message_parser.looks_markdown(turn.full_response),
        **more,
    }


async def _flush_inflight(turn) -> bool:
    """Write what changed in the turn's in-flight row since the last write; wait for it to land.

    The caller holds ``turn.state_lock`` (the chunk loop holds it for every
    chunk), so the captured state and its event offset describe the same moment.
    """
    write = await _capture(turn)
    return True if write is None else await _land(turn, write)


async def _capture(turn) -> Optional[inflight_draft.InflightWrite]:
    _flush_thinking(turn)
    if not (turn.full_response or turn.tool_calls_log or turn.model_steps or turn.thinking_log):
        return None
    return await turn.draft.capture(turn, _thinking_payload(turn))


async def _land(turn, write: inflight_draft.InflightWrite) -> bool:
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


async def _flush_pending(turn) -> None:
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


async def _checkpoint_loop(turn) -> None:
    while True:
        await asyncio.sleep(turn.inflight_interval_s)
        await _flush_pending(turn)


def _commit_cancelled_partial(turn) -> None:
    """把用户按下停止那一刻已产出的正文与工具卡片落库。

    cancel_run 先写终态并清租约，之后 journal.complete 的 CAS 必然失败，
    worker 再也借不到 commit_effect 提交本轮输出 —— 所以这里直接写库。
    message_id 固定，用 upsert 保证重复取消 / 恢复不会留下两条。
    """
    _flush_thinking(turn)
    if not (turn.full_response or turn.tool_calls_log or turn.model_steps or turn.thinking_log):
        return
    # 停下来时还没回结果的工具：不标记的话前端按"缺 status 即成功"渲染，
    # 刷新后一张没跑完的卡片会显示成执行成功。模型侧的记录由 _model_steps_payload
    # 配平：悬空的调用补一条结局未知的结果，下一轮模型看到的是事实而不是半步。
    for _tc in turn.tool_calls_log:
        if "result" not in _tc and not _tc.get("status"):
            _tc["status"] = "interrupted"
    _ws_pinned = _workspace_mod.get_pinned()
    _extra = {
        "timestamp": now_iso(),
        "is_markdown": bool(
            "\n" in turn.full_response or "```" in turn.full_response or "**" in turn.full_response
        ),
        "message_id": turn.current_message_id,
        "run_id": turn.run_id,
        "cancelled": True,
        "artifacts": _ws_pinned,
        "workspace_files": _workspace_mod.get_pinned_file_ids(),
        "duration_ms": int((time.monotonic() - turn.run_started_monotonic) * 1000),
        "segments": turn.segments.payload(),
    }
    if turn.context.get("model_provider_id"):
        _extra["model_provider_id"] = turn.context.get("model_provider_id")
    _route = route_metadata(turn.context)
    if _route is not None:
        _extra["intent_route"] = _route
    from core.projects.edition import project_scope_from_context

    with engine.SessionLocal() as db:
        _upsert_assistant(
            services_ChatService_module.ChatService(db),
            turn,
            model_steps=_model_steps_payload(turn),
            extra_data=_extra,
        )
        _persist_artifacts(
            db,
            turn.user_id,
            turn.chat_id,
            _ws_pinned,
            scope=project_scope_from_context(turn.context),
            commit=False,
        )
        db.commit()


def _persist_cancelled_partial(turn) -> None:
    try:
        _commit_cancelled_partial(turn)
    except Exception:  # noqa: BLE001 - 落库失败不能吞掉取消收尾
        logger.warning(
            "chat_run_cancelled_partial_persist_failed",
            run_id=turn.run_id,
            exc_info=True,
        )
