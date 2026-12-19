"""Drive one agent reply and yield its SSE events."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from agentscope.message import Msg
from core.llm.runtime import stream_events
from core.db.threads import run_db
from core.harness import log_writer
from core.infra.logging import LogContext
from core.llm import constants as llm_constants
from core.llm.constants import KIND_USER_INPUT, POLICY_NEVER, SESSION_CONTEXT_META_KEY, SUBAGENT_QUEUE_KIND
from core.llm.context.items import ContextItem
from core.llm.context.rendering import next_request_sequence, render_context_item, render_session_input
from core.llm.runtime.message_compat import session_to_msgs
from core.sandbox.constants import KIND_DESIGN_PICK

logger = logging.getLogger(__name__)


def _drain_queue(q: Optional[asyncio.Queue]) -> list:
    out: list = []
    if q is None:
        return out
    while True:
        try:
            out.append(q.get_nowait())
        except asyncio.QueueEmpty:
            return out


def effective_session_messages(
    session_messages: List[Dict[str, Any]], effective_user_message: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """Return the effective request rows and latest user text without mutating stored history."""
    if effective_user_message is not None:
        session_messages = list(session_messages)
        if session_messages and session_messages[-1].get("role") in ("user", "human"):
            session_messages[-1] = {**session_messages[-1], "content": effective_user_message}
        else:
            session_messages.append({"role": "user", "content": effective_user_message})
    last_user_text = next(
        (str(row.get("content") or "") for row in reversed(session_messages or []) if row.get("role") in ("user", "human")),
        "",
    )
    return session_messages, last_user_text


async def load_request_input(agent: Any, session_messages: List[Dict[str, Any]]) -> Optional[Msg]:
    """Load history into ``agent.state.context`` and render the latest user input."""
    history = list(session_messages)
    last_user_row = history.pop() if history and history[-1].get("role") in ("user", "human") else None
    last_user_content = last_user_row.get("content", "") if last_user_row else ""
    if history:
        try:
            agent.state.context.extend(await run_db(session_to_msgs, history))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[stream] load history failed: %s", exc)
    if not last_user_content:
        return None
    request_seq = next_request_sequence(agent.state.context)
    if isinstance((last_user_row or {}).get(SESSION_CONTEXT_META_KEY), dict):
        return render_session_input(last_user_row, created_seq=request_seq)
    item_id = f"request:user_input:{request_seq}"
    return render_context_item(ContextItem.create(
        item_id=item_id, kind=KIND_USER_INPUT, origin="user:chat", trust="user",
        visibility="model", priority=1_000, token_budget=100_000, truncation_policy=POLICY_NEVER,
        content=last_user_content, cache_class="dynamic", created_seq=request_seq,
        render_role="user", render_name="user", message_group=item_id,
    ))


async def stream(
    self, session_messages: List[Dict[str, Any]], context: Dict[str, Any],
    *, effective_user_message: Optional[str] = None,
) -> AsyncIterator[Tuple[str, Any]]:
    agent = self.agent
    session_messages, _last_user_text = effective_session_messages(session_messages, effective_user_message)
    st = agent.state
    try:
        st.apply_request_context(context, _last_user_text)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[stream] set agent.state failed: %s", exc)
    self._enable_thinking = bool(context.get("enable_thinking", True))

    async for _vision_event in self._prepare_vision_evidence(st):
        yield _vision_event

    _log_ctx = LogContext(user_id=st.user_id or None, chat_id=st.chat_id or None)
    _log_ctx.__enter__()
    user_msg = await load_request_input(agent, session_messages)

    from core.llm.subagents import stream as _subagent_stream
    from core.llm.tools import confirmation as _mc, user_questions as _user_questions

    _confirm_chat_id = st.chat_id or None

    def _drain_human_interaction_events() -> list:
        events: list = []
        for signal in _drain_queue(_mc.get_ui_queue(_confirm_chat_id)):
            events.append(("design_pick" if (signal or {}).get("kind") == KIND_DESIGN_PICK else "file_confirm", signal))
        for signal in _drain_queue(_user_questions.get_ui_queue(_confirm_chat_id)):
            if (ev_name := signal.get("event")) == "requested":
                events.append(("user_question", signal))
            elif ev_name == "resolved":
                events.append(("user_question_resolved", signal))
        return events

    event_q: asyncio.Queue = asyncio.Queue()
    _DONE = object()
    _subagent_stream.attach(st.chat_id, asyncio.get_running_loop(), event_q)

    async def _produce():
        try:
            async for ev in agent.reply_stream(inputs=user_msg):
                result_step = None
                if type(ev).__name__ == "ToolResultEndEvent":
                    tid = getattr(ev, "tool_call_id", "") or ""
                    result_step = await self._tool_result_step(tid)
                    if result_step is None:
                        raise RuntimeError(f"Tool result {tid} is missing from model context")
                await event_q.put(("ev", (ev, result_step)))
        except asyncio.CancelledError:
            raise
        except BaseException as e:  # noqa: BLE001
            import traceback

            logger.error("Agent reply_stream failed: %r\n%s", e, traceback.format_exc())
            await event_q.put(("err", e))
        finally:
            await event_q.put(("done", _DONE))

    self._producer_task = asyncio.create_task(_produce())
    _stream_start = _last_progress_ts = time.monotonic()
    _first_event_logged = False

    def _log_first_event(out: Tuple[str, Any]) -> bool:
        _ttfe = (time.monotonic() - _stream_start) * 1000
        logger.info("[stream] TTFE: %.0fms, type=%s", _ttfe, out[0])
        return True

    _poll_interval = llm_constants.QUEUE_POLL_INTERVAL_S
    deltas = self._deltas

    try:
        while True:
            for progress in st.pending_mcp_progress:
                if progress.get("tool_id") in self._pending_tool_calls:
                    for out in deltas.feed(("tool_progress", progress)):
                        yield out
            st.pending_mcp_progress = []
            for _human_event in _drain_human_interaction_events():
                for out in deltas.feed(_human_event):
                    yield out
            _due = deltas.deadline()
            _timeout = _poll_interval
            if _due is not None:
                _timeout = _due - time.monotonic()
                if _timeout <= 0:
                    # The buffered delta is due: it goes out before whatever
                    # is queued behind it.
                    for out in deltas.flush_due():
                        yield out
                    continue
                _timeout = min(_timeout, _poll_interval)
            try:
                # The common case — an event already queued — costs no timer
                # and no task; only an idle queue waits under a deadline.
                kind, payload = event_q.get_nowait()
            except asyncio.QueueEmpty:
                try:
                    async with asyncio.timeout(_timeout):
                        kind, payload = await event_q.get()
                except TimeoutError:
                    kind = None
            if kind is None:
                _flushed = deltas.flush_due()
                if _flushed:
                    for out in _flushed:
                        yield out
                    continue
                if _due is not None:
                    continue
                if self._model_call_inflight:
                    _now = time.monotonic()
                    if _now - _last_progress_ts >= llm_constants.MODEL_PROGRESS_MIN_INTERVAL_S:
                        _last_progress_ts = _now
                        yield ("model_progress", None)
                        continue
                yield ("heartbeat", None)
                continue
            if kind in {"done", "err"}:
                for _human_event in _drain_human_interaction_events():
                    for out in deltas.feed(_human_event):
                        yield out
                for out in deltas.drain():
                    yield out
                if kind == "err":
                    yield ("error", payload)
                break
            if kind == SUBAGENT_QUEUE_KIND:
                _first_event_logged = True
                for out in deltas.feed(("subagent_event", payload)):
                    yield out
                continue

            payload, result_step = payload
            if isinstance(steer_delivery := getattr(agent.state, "steer_delivery", None), dict):
                agent.state.steer_delivery = None
                for out in deltas.feed(("steer_applied", dict(steer_delivery))):
                    yield out
            _mapped_any = False
            if stream_events.is_delta_event(payload):
                # One raw token: mapped and merged synchronously, no generator.
                for out in self.feed_delta(payload):
                    _first_event_logged = _first_event_logged or _log_first_event(out)
                    _mapped_any = True
                    yield out
            else:
                async for out in self._map_event(payload, result_step=result_step):
                    _first_event_logged = _first_event_logged or _log_first_event(out)
                    _mapped_any = True
                    yield out
            if not _mapped_any and deltas.deadline() is None:
                _now = time.monotonic()
                if _now - _last_progress_ts >= llm_constants.MODEL_PROGRESS_MIN_INTERVAL_S:
                    _last_progress_ts = _now
                    yield ("model_progress", None)
    except Exception as e:  # noqa: BLE001
        for out in deltas.drain():
            yield out
        yield ("error", e)
    finally:
        await self.stop_producer()
        try:
            _subagent_stream.detach(st.chat_id)
        except Exception as fallback_error:  # noqa: BLE001
            from core.infra.failures import record_best_effort_failure

            record_best_effort_failure("core.llm.runtime.stream_loop:stream", fallback_error)
        for _tid, _rec in list(self._pending_tool_calls.items()):
            try:
                _started_mono = _rec.get("started_monotonic")
                log_writer.schedule_tool_call_write({
                    "user_id": st.user_id or None, "chat_id": st.chat_id or None,
                    "tool_name": _rec.get("tool_name", "unknown"), "tool_call_id": _tid,
                    "tool_args": _rec.get("tool_args"), "tool_result": None, "status": "failed",
                    "error_message": "no tool_result received (stream ended)",
                    "duration_ms": int((time.monotonic() - _started_mono) * 1000) if _started_mono else None,
                    "started_at": _rec.get("started_at"),
                })
            except Exception:
                logger.debug("pending tool_call flush failed", exc_info=True)
        self._pending_tool_calls.clear()
        deltas.reset()
        try:
            _log_ctx.__exit__(None, None, None)
        except Exception as fallback_error:
            from core.infra.failures import record_best_effort_failure

            record_best_effort_failure("core.llm.runtime.stream_loop:stream", fallback_error)
