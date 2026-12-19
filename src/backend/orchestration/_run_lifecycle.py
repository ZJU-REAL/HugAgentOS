"""Shared leased-run lifecycle helper for plan & autonomous-loop background workers."""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, Callable, Dict, Optional

import core.runs.events.writer as writer
import core.runs.journal as run_journal
import core.runs.ownership as ownership
import core.runs.runtime as runtime
from core.db.threads import run_db
from core.infra.logging import get_logger
from core.runs import constants as run_constants
from core.runs.tool_effects import errors as errors_module

logger = get_logger(__name__)


class WorkflowRunLifecycle:
    """Encapsulates run-lease claim, heartbeat, event offset tracking, and terminal transitions."""

    def __init__(
        self,
        *,
        run_id: str,
        chat_id: str,
        message_id: str,
        kind: str,
        log_prefix: str,
        error_event_type: str,
        error_extra: Optional[Dict[str, Any]] = None,
        journal_owner: Optional[str] = None,
        pending_only: bool = True,
        record_worker_started: bool = False,
        cancel_reason: str = "worker cancelled",
        error_max_len: int = 200,
    ) -> None:
        self.run_id = run_id
        self.chat_id = chat_id
        self.message_id = message_id
        self.kind = kind
        self.log_prefix = log_prefix
        self.error_event_type = error_event_type
        self.error_extra = dict(error_extra or {})
        self.owner = journal_owner or ownership.new_worker_owner(run_id)
        self.journal = ownership.journal()
        self.pending_only = pending_only
        self.record_worker_started = record_worker_started
        self.cancel_reason = cancel_reason
        self.error_max_len = error_max_len

        self.lease_lost = asyncio.Event()
        self.heartbeat: Optional[asyncio.Task] = None
        self.offsets: Any = None
        self._emit_fn: Optional[Callable[..., Any]] = None

    async def claim(self) -> bool:
        claim_kwargs: Dict[str, Any] = {
            "owner": self.owner,
            "lease_seconds": run_constants.RUN_LEASE_SECONDS,
        }
        if self.pending_only:
            claim_kwargs["pending_only"] = True
        if not await run_db(self.journal.claim, self.run_id, **claim_kwargs):
            logger.info(f"{self.log_prefix}_claim_skipped", run_id=self.run_id, owner=self.owner)
            return False

        if self.record_worker_started:
            try:
                await run_db(
                    self.journal.append_operation,
                    self.run_id,
                    owner=self.owner,
                    operation_type="worker_started",
                    phase="pre_model",
                    safety="replayable",
                )
            except run_journal.RunLeaseLost:
                logger.warning(
                    f"{self.log_prefix}_fenced_before_start", run_id=self.run_id, owner=self.owner
                )
                return False

        current = asyncio.current_task()
        if current is None:  # pragma: no cover
            raise RuntimeError(f"{self.log_prefix} worker has no asyncio task")
        self.heartbeat = asyncio.create_task(
            ownership.lease_heartbeat(self.run_id, self.owner, current, self.lease_lost),
            name=f"{self.log_prefix}_lease:{self.run_id}",
        )
        self.offsets = writer.EventOffsets(
            self.journal, self.run_id, self.owner, lease_lost=self.lease_lost
        )
        self._emit_fn = self.offsets.emit
        return True

    def set_emitter(self, emit_fn: Callable[..., Any]) -> None:
        self._emit_fn = emit_fn

    async def emit(self, event: Dict[str, Any], *, terminal: bool = False) -> None:
        assert self._emit_fn is not None
        await self._emit_fn(event, terminal=terminal)

    async def emit_started(self, **extra: Any) -> None:
        await self.emit(
            {
                "type": "run_started",
                "run_id": self.run_id,
                "message_id": self.message_id,
                "chat_id": self.chat_id,
                "started_at": int(time.time() * 1000),
                "kind": self.kind,
                **extra,
            }
        )

    @contextlib.contextmanager
    def bind_tool_context(self):
        from core.harness.tool_call_context import CURRENT_RUN_BINDING

        token = CURRENT_RUN_BINDING.set((self.run_id, self.owner))
        try:
            yield
        finally:
            CURRENT_RUN_BINDING.reset(token)

    async def _emit_terminal(self, *, cancelled: bool = False) -> None:
        payload: Dict[str, Any] = {"type": run_constants.TERMINAL_TYPE, "chat_id": self.chat_id}
        if cancelled:
            payload["_cancelled"] = True
        await self.emit(payload, terminal=True)

    async def _emit_error(self, message: str, *, cancelled: bool = False) -> None:
        payload: Dict[str, Any] = {
            "type": self.error_event_type,
            **self.error_extra,
            "error": message,
        }
        if cancelled:
            payload["_cancelled"] = True
        await self.emit(payload, terminal=True)
        await self._emit_terminal(cancelled=cancelled)

    async def complete(
        self,
        *,
        status: str = "completed",
        usage: Optional[Dict[str, Any]] = None,
        commit_effect: Optional[Callable[[Any], None]] = None,
        committed_operation: Optional[Dict[str, Any]] = None,
        on_cas_lost_if_cancelled: Optional[Callable[[], None]] = None,
    ) -> bool:
        completed = await run_db(
            self.journal.complete,
            self.run_id,
            owner=self.owner,
            status=status,
            usage=usage,
            last_event_offset=self.offsets.last,
            commit_effect=commit_effect,
            committed_operation=committed_operation,
        )
        if completed:
            await self._emit_terminal()
            return True
        if on_cas_lost_if_cancelled is not None and await run_db(
            ownership.cancelled_by_user, self.run_id
        ):
            await run_db(on_cas_lost_if_cancelled)
        else:
            logger.warning(
                f"{self.log_prefix}_terminal_cas_lost", run_id=self.run_id, owner=self.owner
            )
        return False

    async def pause_for_unknown_tool_outcome(self, exc: BaseException) -> None:
        if await run_db(
            self.journal.needs_attention,
            self.run_id,
            owner=self.owner,
            reason=f"tool outcome pending policy recovery: {exc}",
        ):
            await self._emit_error("工具调用结果无法安全确定，任务已暂停等待处理")

    async def handle_cancelled(
        self,
        *,
        on_fenced_cancelled: Optional[Callable[[], None]] = None,
        partial_effect_factory: Optional[
            Callable[[str], tuple[Optional[Callable[[Any], None]], Optional[Dict[str, Any]]]]
        ] = None,
        check_already_cancelled: bool = False,
    ) -> None:
        if self.lease_lost.is_set():
            logger.warning(f"{self.log_prefix}_worker_fenced", run_id=self.run_id, owner=self.owner)
            if on_fenced_cancelled is not None and await run_db(
                ownership.cancelled_by_user, self.run_id
            ):
                await run_db(on_fenced_cancelled)
            return

        commit_effect, committed_op = (
            partial_effect_factory("cancelled") if partial_effect_factory else (None, None)
        )
        complete_kwargs: Dict[str, Any] = {
            "owner": self.owner,
            "status": "cancelled",
            "failure_reason": self.cancel_reason,
            "last_event_offset": self.offsets.last,
        }
        if commit_effect is not None:
            complete_kwargs["commit_effect"] = commit_effect
        if committed_op is not None:
            complete_kwargs["committed_operation"] = committed_op

        cancelled = await run_db(self.journal.complete, self.run_id, **complete_kwargs)
        if check_already_cancelled:
            current = await run_db(runtime.get_run, self.run_id)
            if cancelled or (current is not None and current.status == "cancelled"):
                logger.info(f"{self.log_prefix}_run_cancelled", run_id=self.run_id)
            else:
                logger.warning(
                    f"{self.log_prefix}_cancel_cas_lost", run_id=self.run_id, owner=self.owner
                )
                return
        elif not cancelled:
            return
        else:
            logger.info(f"{self.log_prefix}_cancelled", run_id=self.run_id)

        await self._emit_error("任务已被用户取消", cancelled=True)

    async def handle_exception(
        self,
        exc: Exception,
        *,
        partial_effect_factory: Optional[
            Callable[[str], tuple[Optional[Callable[[Any], None]], Optional[Dict[str, Any]]]]
        ] = None,
    ) -> None:
        nested_unknown = errors_module.find_tool_outcome_unknown(exc)
        if nested_unknown is not None:
            await self.pause_for_unknown_tool_outcome(nested_unknown)
            return

        logger.error(f"{self.log_prefix}_failed", run_id=self.run_id, error=str(exc), exc_info=True)
        commit_effect, committed_op = (
            partial_effect_factory("failed") if partial_effect_factory else (None, None)
        )
        complete_kwargs: Dict[str, Any] = {
            "owner": self.owner,
            "status": "failed",
            "failure_reason": str(exc)[:1000],
            "last_event_offset": self.offsets.last,
        }
        if commit_effect is not None:
            complete_kwargs["commit_effect"] = commit_effect
        if committed_op is not None:
            complete_kwargs["committed_operation"] = committed_op

        failed = await run_db(self.journal.complete, self.run_id, **complete_kwargs)
        if failed:
            await self._emit_error(str(exc)[: self.error_max_len])

    async def close(self) -> None:
        if self.heartbeat is not None:
            self.heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.heartbeat
        await writer.expire_stream(self.run_id)
