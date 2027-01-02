"""Drive one agent reply and yield its SSE events."""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
from contextlib import aclosing
from typing import TYPE_CHECKING, Any, AsyncIterator, Dict, Iterable, List, Optional, Tuple

from agentscope.message import Msg
from core.agent import constants as llm_constants
from core.agent.constants import SESSION_CONTEXT_META_KEY, SUBAGENT_QUEUE_KIND
from core.agent.context.items import ContextItem
from core.agent.context.messages.history import session_to_msgs
from core.agent.context.messages.live_input import (
    next_request_sequence,
    render_context_item,
    render_session_input,
)
from core.agent.interaction import confirmation, user_questions
from core.agent.loop.streaming import stream_events
from core.agent.loop.streaming.stream_events import Event
from core.agent.subagents import stream as subagent_stream
from core.foundation.db.threads import run_db
from core.foundation.harness.constants import KIND_USER_INPUT, POLICY_NEVER
from core.foundation.infra.failures import record_best_effort_failure
from core.foundation.infra.logging import LogContext
from core.foundation.observability import log_writer
from core.workspace.sandbox.constants import KIND_DESIGN_PICK

if TYPE_CHECKING:
    from core.agent.loop.streaming.streaming_agent import StreamingAgent

logger = logging.getLogger(__name__)

_FAILURE_SITE = "core.agent.loop.streaming.stream_loop:stream"


def _drain_queue(q: Optional[asyncio.Queue]) -> list:
    out: list = []
    while q is not None and not q.empty():
        out.append(q.get_nowait())
    return out


def effective_session_messages(
    session_messages: List[Dict[str, Any]],
    effective_user_message: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """Return the effective request rows and latest user text without mutating stored history."""
    if effective_user_message is not None:
        session_messages = list(session_messages)
        if session_messages and session_messages[-1].get("role") in ("user", "human"):
            session_messages[-1] = {**session_messages[-1], "content": effective_user_message}
        else:
            session_messages.append({"role": "user", "content": effective_user_message})
    last_user_text = next(
        (
            str(row.get("content") or "")
            for row in reversed(session_messages or [])
            if row.get("role") in ("user", "human")
        ),
        "",
    )
    return session_messages, last_user_text


async def load_request_input(agent: Any, session_messages: List[Dict[str, Any]]) -> Optional[Msg]:
    """Load history into ``agent.state.context`` and render the latest user input."""
    history = list(session_messages)
    last_user_row = (
        history.pop() if history and history[-1].get("role") in ("user", "human") else None
    )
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
    return render_context_item(
        ContextItem.create(
            item_id=item_id,
            kind=KIND_USER_INPUT,
            origin="user:chat",
            trust="user",
            visibility="model",
            priority=1_000,
            token_budget=100_000,
            truncation_policy=POLICY_NEVER,
            content=last_user_content,
            cache_class="dynamic",
            created_seq=request_seq,
            render_role="user",
            render_name="user",
            message_group=item_id,
        )
    )


# Kinds on the event queue besides a sub-agent's: an agent event with its tool result
# record, the error that ended the reply, and the end of the reply.
_AGENT, _FAILED, _ENDED = "ev", "err", "done"


class _ReplyLoop:
    """Runs one agent reply in its own task and merges everything the client should see.

    Besides the agent's events the queue carries sub-agent events; confirmations,
    questions and MCP progress have sources of their own, looked at between events.
    """

    def __init__(self, stream: StreamingAgent, user_msg: Optional[Msg]) -> None:
        self._stream = stream
        self._state = stream.agent.state
        self._user_msg = user_msg
        self._chat_id = self._state.chat_id or None
        self._deltas = stream._deltas
        self._queue: asyncio.Queue = asyncio.Queue()
        self._started = self._last_progress = time.monotonic()
        self._first_event_logged = False

    def start(self) -> None:
        subagent_stream.attach(self._state.chat_id, asyncio.get_running_loop(), self._queue)
        self._stream._producer_task = asyncio.create_task(self._produce())

    async def _produce(self) -> None:
        try:
            async for ev in self._stream.agent.reply_stream(inputs=self._user_msg):
                result_step = None
                if type(ev).__name__ == "ToolResultEndEvent":
                    call_id = getattr(ev, "tool_call_id", "") or ""
                    result_step = await self._stream.tool_result_step(call_id)
                await self._queue.put((_AGENT, (ev, result_step)))
        except asyncio.CancelledError:
            raise
        except BaseException as e:  # noqa: BLE001
            logger.error("Agent reply_stream failed: %r\n%s", e, traceback.format_exc())
            await self._queue.put((_FAILED, e))
        finally:
            await self._queue.put((_ENDED, None))

    def _human_events(self) -> List[Event]:
        events: List[Event] = []
        for signal in _drain_queue(confirmation.get_ui_queue(self._chat_id)):
            design = (signal or {}).get("kind") == KIND_DESIGN_PICK
            events.append(("design_pick" if design else "file_confirm", signal))
        for signal in _drain_queue(user_questions.get_ui_queue(self._chat_id)):
            if (name := signal.get("event")) == "requested":
                events.append(("user_question", signal))
            elif name == "resolved":
                events.append(("user_question_resolved", signal))
        return events

    def _merged(self, events: Iterable[Event]) -> List[Event]:
        """``events`` behind whatever text was still being merged."""
        return [out for event in events for out in self._deltas.feed(event)]

    def _side_events(self) -> List[Event]:
        """MCP progress of open tool calls and questions to the user since the last look."""
        shown = []
        if progress := self._state.pending_mcp_progress:
            self._state.pending_mcp_progress = []
            shown = [
                ("tool_progress", item)
                for item in progress
                if item.get("tool_id") in self._stream._pending_tool_calls
            ]
        return self._merged([*shown, *self._human_events()])

    def _model_progress(self) -> List[Event]:
        """A sign that work continues, at most once per interval."""
        now = time.monotonic()
        if now - self._last_progress < llm_constants.MODEL_PROGRESS_MIN_INTERVAL_S:
            return []
        self._last_progress = now
        return [("model_progress", None)]

    async def _next(self, timeout: float) -> Optional[Tuple[str, Any]]:
        """The next queued item, or None when none arrives in time."""
        try:
            # The common case — an event already queued — costs no timer
            # and no task; only an idle queue waits under a deadline.
            return self._queue.get_nowait()
        except asyncio.QueueEmpty:
            try:
                async with asyncio.timeout(timeout):
                    return await self._queue.get()
            except TimeoutError:
                return None

    def _idle_events(self) -> List[Event]:
        silent_model = self._stream._model_call_inflight
        return (self._model_progress() if silent_model else []) or [("heartbeat", None)]

    def _steer_events(self) -> List[Event]:
        """Tell the client once that its mid-run instruction reached the model."""
        delivery = getattr(self._state, "steer_delivery", None)
        if not isinstance(delivery, dict):
            return []
        self._state.steer_delivery = None
        return self._merged([("steer_applied", dict(delivery))])

    def _note_first(self, event: Event) -> None:
        if not self._first_event_logged:
            self._first_event_logged = True
            elapsed_ms = (time.monotonic() - self._started) * 1000
            logger.info("[stream] TTFE: %.0fms, type=%s", elapsed_ms, event[0])

    async def events(self) -> AsyncIterator[Event]:
        while True:
            for out in self._side_events():
                yield out
            timeout = llm_constants.QUEUE_POLL_INTERVAL_S
            if (due := self._deltas.deadline()) is not None:
                timeout = min(timeout, due - time.monotonic())
                if timeout <= 0:
                    # The buffered delta is due: it goes out before whatever
                    # is queued behind it.
                    for out in self._deltas.flush_due():
                        yield out
                    continue
            item = await self._next(timeout)
            if item is None:
                if due is None:
                    for out in self._idle_events():
                        yield out
                else:
                    for out in self._deltas.flush_due():
                        yield out
                continue
            kind, payload = item
            if kind == _AGENT:
                ev, result_step = payload
                for out in self._steer_events():
                    yield out
                if stream_events.is_delta_event(ev):  # one raw token: nothing to wait for
                    mapped = self._stream.feed_delta(ev)
                else:
                    mapped = await self._stream.map_event(ev, result_step=result_step)
                for out in mapped:
                    self._note_first(out)
                    yield out
                if not mapped and self._deltas.deadline() is None:
                    for out in self._model_progress():
                        yield out
            elif kind == SUBAGENT_QUEUE_KIND:
                self._first_event_logged = True
                for out in self._merged([("subagent_event", payload)]):
                    yield out
            else:
                for out in [*self._merged(self._human_events()), *self._deltas.drain()]:
                    yield out
                if kind == _FAILED:
                    yield ("error", payload)
                return

    async def close(self) -> None:
        """Stop the reply and record the tool calls it leaves without a result."""
        await self._stream.stop_producer()
        try:
            subagent_stream.detach(self._state.chat_id)
        except Exception as error:  # noqa: BLE001
            record_best_effort_failure(_FAILURE_SITE, error)
        for call_id, call in list(self._stream._pending_tool_calls.items()):
            try:
                row = stream_events.tool_log_row(
                    self._stream,
                    call_id,
                    call,
                    failure="no tool_result received (stream ended)",
                )
                log_writer.schedule_tool_call_write({**row, "tool_result": None})
            except Exception:
                logger.debug("pending tool_call flush failed", exc_info=True)
        self._stream._pending_tool_calls.clear()
        self._deltas.reset()


async def stream(
    self: StreamingAgent,
    session_messages: List[Dict[str, Any]],
    context: Dict[str, Any],
    *,
    effective_user_message: Optional[str] = None,
) -> AsyncIterator[Event]:
    """Load the conversation into the agent, run one reply and yield its events."""
    session_messages, last_user_text = effective_session_messages(
        session_messages, effective_user_message
    )
    st = self.agent.state
    try:
        st.apply_request_context(context, last_user_text)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[stream] set agent.state failed: %s", exc)
    self.show_thinking = bool(context.get("enable_thinking", True))

    async for vision_event in self._prepare_vision_evidence(st):
        yield vision_event

    log_context = LogContext(user_id=st.user_id or None, chat_id=st.chat_id or None)
    log_context.__enter__()
    reply = _ReplyLoop(self, await load_request_input(self.agent, session_messages))
    reply.start()
    try:
        async with aclosing(reply.events()) as events:
            async for event in events:
                yield event
    except Exception as e:  # noqa: BLE001
        for out in self._deltas.drain():
            yield out
        yield ("error", e)
    finally:
        await reply.close()
        try:
            log_context.__exit__(None, None, None)
        except Exception as error:
            # The consumer may close the stream from another context.
            record_best_effort_failure(_FAILURE_SITE, error)
