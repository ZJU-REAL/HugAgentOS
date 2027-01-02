"""Wrap an AgentScope agent so it streams SSE events."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from agentscope.agent import Agent
from core.agent.context.additions import attachment_hook
from core.agent.context.budget.usage import build_context_usage_snapshot
from core.agent.context.model_steps import record_tool_result_step
from core.agent.loop.streaming import stream_events, stream_loop
from core.agent.loop.streaming.delta_coalescer import DeltaCoalescer
from core.agent.mcp import cleanup
from core.agent.mcp.lifetime import MCPResource
from core.foundation.harness.constants import SIDE_CALL_SOURCES
from core.foundation.infra.concurrency.background import cancel_and_join
from core.foundation.observability import ledger
from core.models.usage import model_usage_scope
from core.models.vision import attachments as vision_attachments
from core.workspace.files import artifact_bytes

logger = logging.getLogger(__name__)


class StreamingAgent:
    """Wraps an AgentScope 2.0 ``Agent`` to produce streaming SSE events via reply_stream."""

    def __init__(self, agent: Agent, mcp_clients: List[MCPResource]):
        self._producer_task = None
        self.agent = agent
        self.mcp_clients = mcp_clients
        #: Whether reasoning is passed on; ``stream`` takes it from the request context.
        self.show_thinking = False
        self._usage_records: List[Dict[str, int]] = []
        self._context_usage: Optional[Dict[str, Any]] = None
        self._pending_tool_calls: Dict[str, Dict[str, Any]] = {}
        self._tool_name_buf: Dict[str, str] = {}
        self._tool_args_buf: Dict[str, List[str]] = {}
        # Merges text / thinking / tool-argument deltas; feed_delta is their only entry point.
        self._deltas = DeltaCoalescer()
        self._tool_result_buf: Dict[str, List[str]] = {}
        self._model_call_inflight = False
        self._tools_seen: set[str] = set()

    def _drain_model_steps(self) -> List[Dict[str, Any]]:
        state = getattr(self.agent, "state", None)
        if not (pending := getattr(state, "pending_model_steps", None)):
            return []
        drained = list(pending)
        state.pending_model_steps = []
        return drained

    async def tool_result_step(self, tool_call_id: str) -> Dict[str, Any]:
        """The canonical record of the result the agent just put into its context."""
        context = getattr(getattr(self.agent, "state", None), "context", None) or []
        last = context[-1] if context else None
        blocks = (
            last.get_content_blocks("tool_result")
            if getattr(last, "role", "") == "assistant"
            else []
        )
        matches = [block for block in blocks if getattr(block, "id", "") == tool_call_id]
        if not matches:
            raise RuntimeError(f"Tool result {tool_call_id} is missing from model context")
        return await asyncio.to_thread(record_tool_result_step, matches[-1])

    def get_usage(self) -> Dict[str, int]:
        total_prompt = sum(r.get("prompt_tokens", 0) for r in self._usage_records)
        total_completion = sum(r.get("completion_tokens", 0) for r in self._usage_records)
        last = self._usage_records[-1] if self._usage_records else {}
        lp, lc = int(last.get("prompt_tokens", 0) or 0), int(last.get("completion_tokens", 0) or 0)
        return {
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "total_tokens": total_prompt + total_completion,
            "llm_call_count": len(self._usage_records),
            "context_tokens": lp + lc,
            "last_prompt_tokens": lp,
            "last_completion_tokens": lc,
        }

    async def aget_usage(self) -> Dict[str, int]:
        """Derive usage from append-only attempts without blocking the event loop."""
        if run_id := str(getattr(getattr(self.agent, "state", None), "run_id", "") or ""):
            try:
                attempts = await asyncio.wait_for(
                    asyncio.to_thread(ledger.HarnessUsageLedger().attempts, run_id), timeout=1.0
                )
                if model_attempts := tuple(r for r in attempts if r.kind == "model"):
                    skip = {"vision", "compaction", *SIDE_CALL_SOURCES}
                    primary = tuple(
                        r for r in model_attempts if r.metadata.get("source") not in skip
                    )
                    last = (primary or model_attempts)[-1]
                    return {
                        "prompt_tokens": sum(r.usage.prompt_tokens for r in model_attempts),
                        "completion_tokens": sum(r.usage.completion_tokens for r in model_attempts),
                        "cache_read_tokens": sum(r.usage.cache_read_tokens for r in model_attempts),
                        "cache_write_tokens": sum(
                            r.usage.cache_write_tokens for r in model_attempts
                        ),
                        "total_tokens": sum(r.usage.total_tokens for r in model_attempts),
                        "llm_call_count": len(model_attempts),
                        "context_tokens": last.usage.prompt_tokens + last.usage.completion_tokens,
                        "last_prompt_tokens": last.usage.prompt_tokens,
                        "last_completion_tokens": last.usage.completion_tokens,
                    }
            except Exception:
                logger.debug("usage ledger aggregate unavailable", exc_info=True)
        return self.get_usage()

    def get_context_usage(self, usage: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if self._context_usage and self._context_usage.get("exact"):
            return dict(self._context_usage)
        usage = usage or self.get_usage()
        snapshot = build_context_usage_snapshot(
            self.agent,
            prompt_tokens=int(usage.get("last_prompt_tokens", 0) or 0),
            completion_tokens=int(usage.get("last_completion_tokens", 0) or 0),
            model_call_index=len(self._usage_records),
        )
        self._context_usage = snapshot
        return dict(snapshot)

    def restore_context_usage(self, snapshot: Optional[Dict[str, Any]]) -> None:
        self._context_usage = dict(snapshot) if snapshot else None

    async def _prepare_vision_evidence(self, st: Any) -> AsyncIterator[Tuple[str, Any]]:
        try:
            images = vision_attachments.image_attachments(
                list(getattr(st, "uploaded_files", None) or []), is_image=artifact_bytes.is_image
            )
            if not images or attachment_hook.supports_native_images(
                getattr(st, "model_provider_id", "") or ""
            ):
                return
            yield (
                "vision_progress",
                {
                    "status": "running",
                    "count": len(images),
                    "names": [f.get("name") or "图片" for f in images],
                },
            )
            with model_usage_scope(
                str(getattr(st, "run_id", "") or ""), ledger.HarnessUsageLedger()
            ):
                result = await vision_attachments.transcribe_attachments(
                    images,
                    download_bytes=artifact_bytes.download_artifact_bytes,
                    user_id=getattr(st, "user_id", None),
                )
            if result is not None and result.text:
                st.vision_evidence_text = result.text
            yield (
                "vision_progress",
                {
                    "status": "done",
                    "count": result.count if result else 0,
                    "ok": bool(result and result.ok),
                    "duration_seconds": round(result.duration_seconds, 2) if result else 0.0,
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[stream] vision pre-pass failed, deferring to middleware: %s", exc)
            yield ("vision_progress", {"status": "done", "count": 0, "ok": False})

    def stream(
        self,
        session_messages: List[Dict[str, Any]],
        context: Dict[str, Any],
        *,
        effective_user_message: Optional[str] = None,
    ) -> AsyncIterator[Tuple[str, Any]]:
        """Run one reply on the conversation; its events, until the caller closes the stream."""
        return stream_loop.stream(
            self, session_messages, context, effective_user_message=effective_user_message
        )

    async def map_event(
        self, ev: Any, *, result_step: Optional[Dict[str, Any]] = None
    ) -> List[Tuple[str, Any]]:
        """Map one non-delta AgentScope event, merged by ``self._deltas``.

        Delta events (one per raw token) go through :meth:`feed_delta` instead.
        A merged delta may still be buffered when this returns; whoever drives
        the stream flushes it through ``self._deltas`` (on its deadline, before
        its own events, and at the end).
        """
        events = await stream_events.map_event(self, ev, result_step=result_step)
        return [out for event in events for out in self._deltas.feed(event)]

    def feed_delta(self, ev: Any) -> List[Tuple[str, Any]]:
        """Map one delta event (:func:`stream_events.is_delta_event`), one per raw token, and merge it."""
        mapped = stream_events.map_delta(self, ev)
        return [] if mapped is None else self._deltas.feed(mapped)

    def flush_deltas(self) -> List[Tuple[str, Any]]:
        """What is still being merged; whoever maps events itself sends it at the end."""
        return self._deltas.drain()

    async def stop_producer(self):
        if (task := self._producer_task) is not None:
            await cancel_and_join(task)
            if self._producer_task is task:
                self._producer_task = None

    async def shutdown(self):
        try:
            await self.stop_producer()
        finally:
            try:
                await cleanup.close_clients(self.mcp_clients)
            finally:
                self.mcp_clients = []
