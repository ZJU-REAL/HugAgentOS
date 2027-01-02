"""Bridge awaited compression into the existing run stream, including /compact."""

from __future__ import annotations

import asyncio
import logging
from contextlib import aclosing, suppress
from dataclasses import dataclass

from core.agent.context.budget.admission import request_admission_scope
from core.agent.context.compaction import is_compact_command
from core.chat.compaction import manual
from core.chat.compaction.progress import progress_scope, report_outcome
from core.runs.journal.context_stop import ContextStopCheckpoint

logger = logging.getLogger(__name__)

# Silence after which the consumer gets a sign of life.
_HEARTBEAT_S = 10
# Queued once the producer is done.
_FINISHED = object()


@dataclass
class _WorkflowChunk:
    event: dict
    consumed: asyncio.Future


# Reply to /compact for each manual outcome (see core.chat.compaction.manual).
_MANUAL_REPLIES = {
    "compacted": "上下文已压缩，可以继续对话。",
    "nothing": "没有新的对话需要压缩。",
    "busy": "已有上下文压缩任务正在执行，请稍后重试。",
    "failed": "上下文压缩未完成，请稍后输入 /compact 重试。",
    "disabled": "上下文压缩未启用。",
}
# Outcomes the coordinator does not report itself, so the stream reports them.
_UNREPORTED_REASONS = {"disabled": "disabled", "nothing": "not_needed"}


class _CompactionStream:
    """Runs the workflow (or ``/compact``) in a task of its own and queues what it shows.

    The task lets compaction progress reach the client while the workflow itself is
    waiting for a compaction to finish.
    """

    def __init__(self, workflow, *, session_messages, user_message, raw_user_message, context):
        self._workflow = workflow
        self._session_messages = session_messages
        self._user_message = user_message
        self._raw_user_message = raw_user_message
        self._context = context
        self._chat_id = context.get("chat_id") or ""
        self.run_id = context.get("run_id") or ""
        self._checkpoint = ContextStopCheckpoint()
        self.queue = asyncio.Queue(maxsize=256)
        self.latest_progress = None
        self.closing = False

    async def _on_progress(self, event):
        # A subagent's private context must not be labelled as main context.
        if event.get("chat_id") == self._chat_id and event.get("run_id") == self.run_id:
            self.latest_progress = event
            if not self.closing:
                await self.queue.put(event)

    async def _compact_now(self):
        outcome = (await manual.compact_chat_now(self._chat_id, run_id=self.run_id)).outcome
        reason = _UNREPORTED_REASONS.get(outcome)
        if reason and self.latest_progress is None:
            await report_outcome(self._chat_id, self.run_id, "manual", "skipped", reason)
        await self.queue.put({"type": "content", "delta": _MANUAL_REPLIES[outcome]})
        await self.queue.put({"type": "meta", "manual_compaction": True})

    async def _run_workflow(self, admission):
        async with aclosing(
            self._workflow(
                session_messages=self._session_messages,
                user_message=self._user_message,
                context=self._context,
            )
        ) as stream:
            async for chunk in stream:
                if chunk.get("type") == "meta":
                    admission.check()
                consumed = asyncio.get_running_loop().create_future()
                await self.queue.put(_WorkflowChunk(chunk, consumed))
                # Preserve the original yield boundary: downstream
                # persistence must finish before workflow side effects.
                await consumed
                self._checkpoint.observe(chunk)
        admission.check()

    async def _failure(self, exc, stopped):
        """The error to report: a context stop hides what it caused, once its progress is saved."""
        if stopped is None:
            return exc
        if not stopped.saved:
            try:
                await asyncio.to_thread(self._checkpoint.save, self._context, stopped)
            except Exception as checkpoint_error:
                return checkpoint_error
        return stopped

    async def produce(self):
        try:
            with (
                request_admission_scope(
                    context=self._context, checkpoint=self._checkpoint
                ) as admission,
                progress_scope(
                    self._on_progress, self._chat_id, self.run_id, context=self._context
                ),
            ):
                if is_compact_command(self._raw_user_message):
                    await self._compact_now()
                else:
                    await self._run_workflow(admission)
        except asyncio.CancelledError as cancellation:
            if not self.closing:
                await self.queue.put(cancellation)
            raise
        except Exception as exc:
            failure = await self._failure(exc, admission.stopped)
            if not self.closing:
                await self.queue.put(failure)
            else:
                logger.warning("compaction_stream_cleanup_failed", exc_info=True)
        finally:
            # Cancellation must not block while the consumer is closing.
            if not self.closing and not asyncio.current_task().cancelling():
                await self.queue.put(_FINISHED)

    def idle_event(self) -> dict:
        compacting = self.latest_progress and self.latest_progress["status"] == "running"
        return {"type": "model_progress" if compacting else "heartbeat"}


async def stream_with_compaction(
    workflow, *, session_messages, user_message, raw_user_message, context
):
    """``workflow``'s events with compaction progress and heartbeats mixed in."""
    source = _CompactionStream(
        workflow,
        session_messages=session_messages,
        user_message=user_message,
        raw_user_message=raw_user_message,
        context=context,
    )
    task = asyncio.create_task(source.produce(), name=f"compaction_stream:{source.run_id}")
    try:
        while True:
            try:
                # A deadline on this task, not a task per chunk (wait_for).
                async with asyncio.timeout(_HEARTBEAT_S):
                    item = await source.queue.get()
            except TimeoutError:
                yield source.idle_event()
                continue
            if item is _FINISHED:
                break
            if isinstance(item, BaseException):
                raise item
            if isinstance(item, _WorkflowChunk):
                yield item.event
                if not item.consumed.done():
                    item.consumed.set_result(None)
            else:
                yield item
    finally:
        source.closing = True
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
