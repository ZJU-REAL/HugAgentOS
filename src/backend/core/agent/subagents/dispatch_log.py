"""One sub-agent dispatch as the call log and the chat's sidebar see it."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from core.agent.subagents import stream as subagent_stream
from core.foundation.harness.tool_call_context import CURRENT_TOOL_CALL_ID
from core.foundation.infra.concurrency.background import settle_task
from core.foundation.observability import log_writer

logger = logging.getLogger(__name__)


@dataclass
class DispatchLog:
    """Opened once, finished exactly once, however the dispatch ends."""

    chat_id: Optional[str]
    agent_id: str
    agent_name: str
    streaming: bool
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started: float = field(default_factory=time.monotonic)
    tool_calls: int = 0
    _ids: Dict[str, str] = field(default_factory=dict)
    _opened: Optional[asyncio.Task] = None
    _closed: Optional[asyncio.Task] = None

    def open(self, record: Dict[str, Any]) -> None:
        if self.streaming:
            self._ids = {
                "parent_tool_id": CURRENT_TOOL_CALL_ID.get("") or "",
                "sub_run_id": uuid.uuid4().hex[:12],
            }
            task = record["input_messages"]["task"]
            self.emit({"sub_type": "start", "task": task[:200]})
        self._opened = asyncio.create_task(log_writer.start_subagent_log({"id": self.id, **record}))

    def emit(self, step: Dict[str, Any]) -> None:
        """Show one step of the child in the chat's sidebar."""
        if step.get("sub_type") == "tool_result":
            self.tool_calls += 1
        if self.streaming:
            shown = {"agent_id": self.agent_id, "agent_name": self.agent_name, **step}
            subagent_stream.push(self.chat_id, {**self._ids, **shown})

    async def opened(self) -> None:
        await asyncio.shield(self._opened)

    async def close(self, status: str, *, output: str = "", error: Optional[str] = None) -> None:
        if self._closed is None:
            self._closed = asyncio.create_task(self._record_end(status, output, error))
        await asyncio.shield(self._closed)

    async def _record_end(self, status: str, output: str, error: Optional[str]) -> None:
        await self._opened
        await log_writer.finish_subagent_log(
            self.id,
            status=status,
            output_content=output or None,
            tool_calls_count=self.tool_calls,
            error_message=error,
            duration_ms=int((time.monotonic() - self.started) * 1000),
        )
        self.emit({"sub_type": "end", "ok": status == "success", "status": status})

    async def close_cancelled(self, child: Optional[asyncio.Task]) -> None:
        """Wait for the child to stop, not just the cancelled shield. A child
        cancelled before its first step never starts a model/tool call."""
        if child is not None:
            try:
                await settle_task(child)
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("subagent cleanup failed after cancellation")
        await settle_task(self._opened)
        await self.close("cancelled", error="parent task cancelled")
