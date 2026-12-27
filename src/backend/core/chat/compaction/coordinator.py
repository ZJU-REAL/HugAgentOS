"""Watermarked compaction coordinator and its observable lifecycle."""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Callable, Dict, List, Optional

from core.chat.compaction import summary as summary_model
from core.chat.compaction.history import covered_answer_part, normalize_rows
from core.chat.compaction.progress import finish_progress, report_outcome, start_progress
from core.config import settings as config_settings
from core.db.threads import run_db
from core.llm.context import budget, compaction as C

logger = logging.getLogger(__name__)


async def _settle_database_task(task: asyncio.Task):
    """Wait for a database thread even if cancellation is requested again."""
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                raise


class CompactionCoordinator:
    """Transaction coordinator shared by every compaction phase (watermark + lease + CAS)."""

    def __init__(self, chat_id: str, *, run_id: str = "", hook_bus: Any = None):
        self.chat_id = chat_id
        self.run_id = run_id
        self.owner = f"compactor:{uuid.uuid4().hex}"
        self.outcome = ""
        self.tokens_before: Optional[int] = None
        self.tokens_after: Optional[int] = None
        if hook_bus is not None:
            self.hook_bus = hook_bus
        elif run_id:
            from core.harness.events import EventSink
            from core.harness.hooks import HookBus
            from core.harness.ledger import DurableEventStore, HarnessUsageLedger

            self.hook_bus = HookBus(
                event_sink=EventSink(DurableEventStore()), usage_recorder=HarnessUsageLedger()
            )
        else:
            self.hook_bus = None

    def _with_chat_service(self, fn: Callable[[Any], Any]) -> Any:
        from core.chat.service import ChatService
        from core.db.engine import SessionLocal

        with SessionLocal() as db:
            return fn(ChatService(db))

    def _acquire(self):
        lease_s = max(30, int(config_settings.settings.compaction.summarize_timeout_s) + 30)
        return self._with_chat_service(
            lambda svc: svc.acquire_compaction_snapshot(self.chat_id, owner=self.owner, lease_seconds=lease_s)
        )

    def _lease_is_live(self) -> bool:
        from core.chat.compaction_snapshots import compaction_lease_held
        from core.db.models import ChatCompactionState

        return self._with_chat_service(
            lambda svc: compaction_lease_held(svc.db.get(ChatCompactionState, self.chat_id))
        )

    def _release(self) -> None:
        self._with_chat_service(lambda svc: svc.release_compaction_lease(self.chat_id, owner=self.owner))

    def _commit(
        self,
        snapshot: Any,
        *,
        summary_text: str,
        replacement: List[Dict[str, Any]],
        manifest: Dict[str, Any],
    ) -> None:
        self._with_chat_service(
            lambda svc: svc.commit_compaction_checkpoint(
                snapshot,
                owner=self.owner,
                summary_text=summary_text,
                replacement_history=replacement,
                replacement_manifest=manifest,
            )
        )

    async def _enforce_hook(self, stage_name: str, data: Dict[str, Any]) -> Dict[str, Any]:
        if self.hook_bus is None:
            return data
        from core.harness.events import thaw_value
        from core.harness.hooks import HookStage, Invocation

        res = await self.hook_bus.enforce(
            Invocation.create(
                run_id=self.run_id,
                stage=getattr(HookStage, stage_name),
                operation_name="context_compaction",
                data=data,
            )
        )
        return {k: thaw_value(res.data[k]) if res.data.get(k) is not None else v for k, v in data.items()}

    async def compact(
        self,
        *,
        phase: C.CompactionPhase = C.CompactionPhase.POST_TURN,
        in_memory_history: Optional[List[Dict[str, Any]]] = None,
        budget_inputs: Optional[Dict[str, Any]] = None,
        token_limit: Optional[int] = None,
        manual: bool = False,
    ) -> Optional[List[Dict[str, Any]]]:
        """Run one compaction phase under a watermark + lease + CAS.

        ``manual`` is a user's explicit ``/compact``: when the whole history fits
        in the verbatim tail it is summarized in full instead of being a no-op.
        """
        self.outcome = "failed"
        self.tokens_before = self.tokens_after = None
        acquire_task = asyncio.create_task(asyncio.to_thread(self._acquire))
        try:
            snapshot = await asyncio.shield(acquire_task)
        except asyncio.CancelledError as cancellation:
            try:
                snapshot = await _settle_database_task(acquire_task)
                if snapshot is not None:
                    await _settle_database_task(asyncio.create_task(asyncio.to_thread(self._release)))
            except Exception:
                logger.warning("compaction_acquire_cleanup_failed chat=%s", self.chat_id, exc_info=True)
            raise cancellation
        except Exception as exc:  # noqa: BLE001
            logger.warning("[compaction] snapshot acquisition failed chat=%s: %r", self.chat_id, exc)
            await report_outcome(self.chat_id, self.run_id, phase.value, "failed", "snapshot")
            return None
        if snapshot is None:
            if phase is C.CompactionPhase.MID_TURN and in_memory_history:
                logger.info("[compaction] lease busy, mid-turn falls back to ephemeral chat=%s", self.chat_id)
                return await summary_model.summarize_without_checkpoint(
                    list(in_memory_history), chat_id=self.chat_id, run_id=self.run_id
                )
            # The snapshot is also refused when no row is newer than the
            # checkpoint (an empty chat, or /compact twice in a row): that is
            # nothing to do, not a competing compactor.
            if await run_db(self._lease_is_live):
                self.outcome = "busy"
                await report_outcome(self.chat_id, self.run_id, phase.value, "skipped", "busy")
            else:
                self.outcome = "nothing"
            return None

        published = False
        progress = None
        terminal_status = None
        try:
            persisted = list(snapshot.replacement_history) + normalize_rows(list(snapshot.source_rows))
            history_in_memory = phase is C.CompactionPhase.MID_TURN and bool(in_memory_history)
            live_history = list(in_memory_history or [])
            history = list(live_history) if history_in_memory else persisted
            if not history:
                self.outcome = "nothing"
                return None

            hooked = await self._enforce_hook("BEFORE_COMPACTION", {"history": history, "budget": dict(budget_inputs or {})})
            history, inputs = hooked["history"], hooked["budget"]
            inputs["messages"] = history
            if "system_prompt" not in inputs:
                inputs["system_prompt"] = await run_db(summary_model._load_base_system_prompt)

            estimate = budget.estimate_context_budget(**inputs)
            active_tokens = estimate["total_estimated_tokens"]
            measured_tokens = (
                budget.resolve_snapshot_active_tokens(snapshot, inputs, -1)
                if phase is C.CompactionPhase.POST_TURN
                else -1
            )
            if measured_tokens > 0:
                active_tokens = measured_tokens
            self.tokens_before = active_tokens
            if token_limit is not None and not budget.should_compact(active_tokens, token_limit):
                self.outcome = "nothing"
                return None

            cfg = config_settings.settings.compaction
            older, recent = C.split_history_for_compaction(history, keep_recent_tokens=cfg.keep_recent_tokens)
            if manual and all(C.is_summary_row(row) for row in older):
                # The user asked for it: when everything since the last summary
                # fits in the tail, the whole history is summarized instead —
                # unless there is nothing but that summary.
                older, recent = C.split_history_for_compaction(history, keep_recent_tokens=0)
                if all(C.is_summary_row(row) for row in older):
                    older = []
            if not older:
                logger.info("[compaction] nothing older than the kept tail chat=%s rows=%d", self.chat_id, len(recent))
                self.outcome = "nothing"
                return None

            progress = await start_progress(self.chat_id, self.run_id, phase.value)
            from core.models.usage import model_usage_scope

            with model_usage_scope(self.run_id, self.hook_bus.usage_recorder if self.hook_bus is not None else None):
                summary = await summary_model._summarize(older, timeout=cfg.summarize_timeout_s)
            if not summary:
                return None

            summary_text = C.format_summary_text(summary)
            replacement = C.build_compacted_history(summary_text, recent)
            replacement = (await self._enforce_hook("AFTER_COMPACTION", {"replacement": replacement, "metadata": {}}))["replacement"]

            replacement_estimate = budget.estimate_context_budget(**{**inputs, "messages": replacement})
            from core.llm.context.usage import build_compaction_context_usage

            self.tokens_after = replacement_estimate["total_estimated_tokens"]
            manifest: Dict[str, Any] = {
                "phase": phase.value,
                "source_high_watermark_seq": snapshot.covered_seq,
                "base_checkpoint_version": snapshot.base_checkpoint_version,
                "budget_estimate": estimate,
                "trigger_active_tokens": active_tokens,
                "trigger_token_limit": token_limit,
                "trigger_source": "provider" if measured_tokens > 0 else "backend_estimate",
                "replacement_budget_estimate": replacement_estimate,
                "replacement_context_usage": build_compaction_context_usage(
                    replacement_estimate,
                    context_window=int(inputs.get("context_window") or 0),
                    model_name=str(inputs.get("model_name") or ""),
                    model_provider_id=str(inputs.get("model_provider_id") or ""),
                ),
            }
            if history_in_memory and snapshot.running_answer_id:
                # The live context this summary replaces already holds the running answer's
                # earlier steps; history loading resumes that answer after them.
                manifest["covered_answer"] = covered_answer_part(snapshot.running_answer_id, live_history)
            commit_task = asyncio.create_task(
                asyncio.to_thread(
                    self._commit, snapshot, summary_text=summary_text, replacement=replacement, manifest=manifest
                )
            )
            try:
                await asyncio.shield(commit_task)
            except asyncio.CancelledError as cancellation:
                try:
                    await _settle_database_task(commit_task)
                    published = True
                except Exception:
                    terminal_status = "failed"
                    logger.warning("compaction_commit_failed_after_cancel chat=%s", self.chat_id, exc_info=True)
                raise cancellation
            published = True
            self.outcome = "compacted"
        except Exception as exc:  # noqa: BLE001
            from core.harness.hooks import HookPaused

            if isinstance(exc, HookPaused):
                raise
            logger.warning("[compaction] checkpoint commit failed chat=%s: %r", self.chat_id, exc)
            if progress is None:
                await report_outcome(self.chat_id, self.run_id, phase.value, "failed", "preparation")
            return None
        finally:
            try:
                if progress is not None:
                    task = asyncio.current_task()
                    status = terminal_status or (
                        "completed" if published else "interrupted" if task and task.cancelling() else "failed"
                    )
                    await finish_progress(progress, status)
            finally:
                if not published:
                    try:
                        await _settle_database_task(asyncio.create_task(asyncio.to_thread(self._release)))
                    except Exception as release_exc:  # noqa: BLE001
                        logger.debug("[compaction] lease release failed chat=%s: %r", self.chat_id, release_exc)

        logger.info(
            "[compaction] checkpoint written chat=%s phase=%s covered_seq=%d msgs=%d→%d summary_len=%d",
            self.chat_id, phase.value, snapshot.covered_seq, len(history), len(replacement), len(summary_text),
        )
        return replacement
