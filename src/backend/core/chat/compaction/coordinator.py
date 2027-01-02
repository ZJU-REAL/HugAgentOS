"""Watermarked compaction coordinator and its observable lifecycle."""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from core.agent.context import compaction as rules
from core.agent.context.budget import estimation
from core.agent.context.budget.usage import build_compaction_context_usage
from core.chat.compaction import summary as summary_model
from core.chat.compaction.history import covered_answer_part, normalize_rows
from core.chat.compaction.progress import finish_progress, report_outcome, start_progress
from core.chat.compaction.snapshots import compaction_lease_held
from core.chat.compaction.types import CompactionSnapshot
from core.chat.service import ChatService
from core.foundation.config import settings as config_settings
from core.foundation.db import engine
from core.foundation.db.models import ChatCompactionState
from core.foundation.db.threads import run_db
from core.foundation.harness.events import EventSink, thaw_value
from core.foundation.harness.hooks import HookBus, HookPaused, HookStage, Invocation
from core.foundation.observability.ledger import DurableEventStore, HarnessUsageLedger
from core.models.usage import model_usage_scope

logger = logging.getLogger(__name__)


async def _settle_database_task(task: asyncio.Task):
    """Wait for a database thread even if cancellation is requested again."""
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                raise


@dataclass
class _Compaction:
    """One compaction under its lease: what it may cover, and how far it got."""

    snapshot: CompactionSnapshot
    phase: rules.CompactionPhase
    # The running turn's own context, which a mid-turn compaction replaces.
    live_history: List[Dict[str, Any]]
    token_limit: Optional[int]
    # The progress entry shown to the user, once there is something to summarize.
    progress: Optional[dict] = None
    published: bool = False
    commit_failed: bool = False

    @property
    def in_memory(self) -> bool:
        return self.phase is rules.CompactionPhase.MID_TURN and bool(self.live_history)


@dataclass(frozen=True)
class _Measured:
    """The history to compact with its budget inputs and what it currently occupies."""

    history: List[Dict[str, Any]]
    inputs: Dict[str, Any]
    estimate: Dict[str, Any]
    active_tokens: int
    from_provider: bool


def _split(history: List[Dict[str, Any]], *, manual: bool):
    """(rows to summarize, rows kept verbatim); nothing to summarize leaves the first empty."""
    keep_recent = config_settings.settings.compaction.keep_recent_tokens
    older, recent = rules.split_history_for_compaction(history, keep_recent_tokens=keep_recent)
    if manual and all(rules.is_summary_row(row) for row in older):
        # The user asked for it: when everything since the last summary
        # fits in the tail, the whole history is summarized instead —
        # unless there is nothing but that summary.
        older, recent = rules.split_history_for_compaction(history, keep_recent_tokens=0)
        if all(rules.is_summary_row(row) for row in older):
            older = []
    return older, recent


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
            self.hook_bus = HookBus(
                event_sink=EventSink(DurableEventStore()), usage_recorder=HarnessUsageLedger()
            )
        else:
            self.hook_bus = None

    def _with_chat_service(self, fn: Callable[[Any], Any]) -> Any:
        with engine.SessionLocal() as db:
            return fn(ChatService(db))

    def _acquire(self):
        lease_s = max(30, int(config_settings.settings.compaction.summarize_timeout_s) + 30)
        return self._with_chat_service(
            lambda svc: svc.acquire_compaction_snapshot(
                self.chat_id, owner=self.owner, lease_seconds=lease_s
            )
        )

    def _lease_is_live(self) -> bool:
        return self._with_chat_service(
            lambda svc: compaction_lease_held(svc.db.get(ChatCompactionState, self.chat_id))
        )

    def _release(self) -> None:
        self._with_chat_service(
            lambda svc: svc.release_compaction_lease(self.chat_id, owner=self.owner)
        )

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
        res = await self.hook_bus.enforce(
            Invocation.create(
                run_id=self.run_id,
                stage=getattr(HookStage, stage_name),
                operation_name="context_compaction",
                data=data,
            )
        )
        return {
            k: thaw_value(res.data[k]) if res.data.get(k) is not None else v
            for k, v in data.items()
        }

    async def compact(
        self,
        *,
        phase: rules.CompactionPhase = rules.CompactionPhase.POST_TURN,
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
        try:
            snapshot = await self._acquire_snapshot()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[compaction] snapshot acquisition failed chat=%s: %r", self.chat_id, exc
            )
            await report_outcome(self.chat_id, self.run_id, phase.value, "failed", "snapshot")
            return None
        if snapshot is None:
            return await self._without_snapshot(phase, in_memory_history)

        work = _Compaction(snapshot, phase, list(in_memory_history or []), token_limit)
        try:
            measured = await self._measure(work, dict(budget_inputs or {}))
            return await self._replace(work, measured, manual=manual) if measured else None
        except HookPaused:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[compaction] checkpoint commit failed chat=%s: %r", self.chat_id, exc)
            if work.progress is None:
                await report_outcome(
                    self.chat_id, self.run_id, phase.value, "failed", "preparation"
                )
            return None
        finally:
            await self._close(work)

    async def _acquire_snapshot(self) -> Optional[CompactionSnapshot]:
        """Take the lease; a cancelled caller gives back one its thread still acquired."""
        acquire_task = asyncio.create_task(asyncio.to_thread(self._acquire))
        try:
            return await asyncio.shield(acquire_task)
        except asyncio.CancelledError as cancellation:
            try:
                if await _settle_database_task(acquire_task) is not None:
                    await self._release_settled()
            except Exception:
                logger.warning(
                    "compaction_acquire_cleanup_failed chat=%s", self.chat_id, exc_info=True
                )
            raise cancellation

    async def _release_settled(self) -> None:
        await _settle_database_task(asyncio.create_task(asyncio.to_thread(self._release)))

    async def _without_snapshot(
        self, phase: rules.CompactionPhase, in_memory_history: Optional[List[Dict[str, Any]]]
    ) -> Optional[List[Dict[str, Any]]]:
        if phase is rules.CompactionPhase.MID_TURN and in_memory_history:
            logger.info(
                "[compaction] lease busy, mid-turn falls back to ephemeral chat=%s", self.chat_id
            )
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

    async def _measure(self, work: _Compaction, inputs: Dict[str, Any]) -> Optional[_Measured]:
        """What would be compacted and how much it occupies; None when it need not be."""
        history = (
            list(work.live_history)
            if work.in_memory
            else [
                *work.snapshot.replacement_history,
                *normalize_rows(list(work.snapshot.source_rows)),
            ]
        )
        if not history:
            self.outcome = "nothing"
            return None
        hooked = await self._enforce_hook(
            "BEFORE_COMPACTION", {"history": history, "budget": inputs}
        )
        history, inputs = hooked["history"], hooked["budget"]
        inputs["messages"] = history
        if "system_prompt" not in inputs:
            inputs["system_prompt"] = await run_db(summary_model.load_base_system_prompt)

        estimate = estimation.estimate_context_budget(**inputs)
        reported = (
            estimation.resolve_snapshot_active_tokens(work.snapshot, inputs, -1)
            if work.phase is rules.CompactionPhase.POST_TURN
            else -1
        )
        active_tokens = reported if reported > 0 else estimate["total_estimated_tokens"]
        self.tokens_before = active_tokens
        if work.token_limit is not None and not estimation.should_compact(
            active_tokens, work.token_limit
        ):
            self.outcome = "nothing"
            return None
        return _Measured(history, inputs, estimate, active_tokens, from_provider=reported > 0)

    async def _replace(
        self, work: _Compaction, measured: _Measured, *, manual: bool
    ) -> Optional[List[Dict[str, Any]]]:
        """Summarize the older part and publish the history that replaces it."""
        older, recent = _split(measured.history, manual=manual)
        if not older:
            logger.info(
                "[compaction] nothing older than the kept tail chat=%s rows=%d",
                self.chat_id,
                len(recent),
            )
            self.outcome = "nothing"
            return None
        work.progress = await start_progress(self.chat_id, self.run_id, work.phase.value)
        recorder = self.hook_bus.usage_recorder if self.hook_bus is not None else None
        with model_usage_scope(self.run_id, recorder):
            summary = await summary_model.summarize(
                older, timeout=config_settings.settings.compaction.summarize_timeout_s
            )
        if not summary:
            return None
        summary_text = rules.format_summary_text(summary)
        hooked = await self._enforce_hook(
            "AFTER_COMPACTION",
            {"replacement": rules.build_compacted_history(summary_text, recent), "metadata": {}},
        )
        replacement = hooked["replacement"]
        await self._publish(
            work, summary_text, replacement, self._manifest(work, measured, replacement)
        )
        self.outcome = "compacted"
        logger.info(
            "[compaction] checkpoint written chat=%s phase=%s covered_seq=%d msgs=%d→%d summary_len=%d",
            self.chat_id,
            work.phase.value,
            work.snapshot.covered_seq,
            len(measured.history),
            len(replacement),
            len(summary_text),
        )
        return replacement

    def _manifest(
        self, work: _Compaction, measured: _Measured, replacement: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        inputs, snapshot = measured.inputs, work.snapshot
        after = estimation.estimate_context_budget(**{**inputs, "messages": replacement})
        self.tokens_after = after["total_estimated_tokens"]
        manifest: Dict[str, Any] = {
            "phase": work.phase.value,
            "source_high_watermark_seq": snapshot.covered_seq,
            "base_checkpoint_version": snapshot.base_checkpoint_version,
            "budget_estimate": measured.estimate,
            "trigger_active_tokens": measured.active_tokens,
            "trigger_token_limit": work.token_limit,
            "trigger_source": "provider" if measured.from_provider else "backend_estimate",
            "replacement_budget_estimate": after,
            "replacement_context_usage": build_compaction_context_usage(
                after,
                context_window=int(inputs.get("context_window") or 0),
                model_name=str(inputs.get("model_name") or ""),
                model_provider_id=str(inputs.get("model_provider_id") or ""),
            ),
        }
        if work.in_memory and snapshot.running_answer_id:
            # The live context this summary replaces already holds the running answer's
            # earlier steps; history loading resumes that answer after them.
            manifest["covered_answer"] = covered_answer_part(
                snapshot.running_answer_id, work.live_history
            )
        return manifest

    async def _publish(
        self,
        work: _Compaction,
        summary_text: str,
        replacement: List[Dict[str, Any]],
        manifest: Dict[str, Any],
    ) -> None:
        """Commit the checkpoint; a cancelled caller waits to learn whether it landed."""
        commit_task = asyncio.create_task(
            asyncio.to_thread(
                self._commit,
                work.snapshot,
                summary_text=summary_text,
                replacement=replacement,
                manifest=manifest,
            )
        )
        try:
            await asyncio.shield(commit_task)
        except asyncio.CancelledError as cancellation:
            try:
                await _settle_database_task(commit_task)
                work.published = True
            except Exception:
                work.commit_failed = True
                logger.warning(
                    "compaction_commit_failed_after_cancel chat=%s", self.chat_id, exc_info=True
                )
            raise cancellation
        work.published = True

    async def _close(self, work: _Compaction) -> None:
        """Settle the progress entry, and give the lease back unless the commit already did."""
        try:
            if work.progress is not None:
                task = asyncio.current_task()
                if work.published:
                    status = "completed"
                elif not work.commit_failed and task and task.cancelling():
                    status = "interrupted"
                else:
                    status = "failed"
                await finish_progress(work.progress, status)
        finally:
            if not work.published:
                try:
                    await self._release_settled()
                except Exception as release_exc:  # noqa: BLE001
                    logger.debug(
                        "[compaction] lease release failed chat=%s: %r",
                        self.chat_id,
                        release_exc,
                    )
