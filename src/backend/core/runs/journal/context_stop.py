"""Atomic context-budget stops under the run's current lease."""

from __future__ import annotations

from core.agent.context.budget.admission import ContextBudgetExceeded
from core.agent.context.model_steps import canonical_steps
from core.foundation.db.models import ChatMessage
from core.runs.journal.lifecycle import release_fences
from core.runs.journal.run_journal import RunJournal


class ContextBudgetJournal(RunJournal):
    def checkpoint_context(
        self, context: dict, stopped: ContextBudgetExceeded, checkpoint=None
    ) -> None:
        self._commit_stop(context, stopped, checkpoint, pause=False)

    def pause_context(self, context: dict, stopped: ContextBudgetExceeded, checkpoint=None) -> None:
        self._commit_stop(context, stopped, checkpoint, pause=True)

    def _commit_stop(self, context, stopped, checkpoint, *, pause):
        run_id, owner, now = context["run_id"], context["journal_owner"], self._clock()
        with self.sessions() as db:
            run = self.locked_owned_run(db, run_id, owner, with_snapshot=True)
            message_id = (
                checkpoint.message_id
                if checkpoint and checkpoint.message_id
                else context.get("message_id") or run.message_id
            )
            message = (
                db.query(ChatMessage)
                .filter_by(
                    message_id=message_id,
                    chat_id=run.chat_id,
                    role="assistant",
                )
                .with_for_update()
                .one_or_none()
            )
            stored_steps = canonical_steps(checkpoint.steps) if checkpoint is not None else None
            if message is not None and checkpoint is not None:
                message.content = checkpoint.content
                message.model_steps = stored_steps or None
            snapshot = {
                "manifest": stopped.manifest,
                "model_context": stopped.context,
                "summary": stopped.summary,
                "model_steps": (
                    stored_steps
                    if checkpoint
                    else (list(message.model_steps or []) if message is not None else [])
                ),
                "assistant_content": (
                    checkpoint.content
                    if checkpoint
                    else (message.content if message is not None else "")
                ),
                "message_id": message_id,
            }
            existing = (run.recovery_snapshot or {}).get("context_budget_stop")
            if stopped.saved and existing:
                snapshot = existing
            run.recovery_snapshot = {
                **(run.recovery_snapshot or {}),
                "context_budget_stop": snapshot,
            }
            run.snapshot_version = int(run.snapshot_version or 0) + 1
            self.append_locked(
                db,
                run,
                owner=owner,
                operation_type="context_budget_stopped",
                phase="context_budget_exceeded",
                safety="manual_review",
                payload={"reason": str(stopped)},
                snapshot_version=run.snapshot_version,
            )
            if pause:
                run.status = "needs_attention"
                run.failure_reason = str(stopped)
                release_fences(run, now)
            run.updated_at = now
            db.commit()
        stopped.saved = True


class ContextStopCheckpoint:
    """What the turn has produced so far, saved if a context budget stops it.

    Answer text is kept as the deltas it streamed in and joined only when read:
    it is read once, on a stop, and appended to on every delta.
    """

    def __init__(self, steps: list[dict] | None = None, content: str = "", message_id: str = ""):
        self.steps: list[dict] = steps if steps is not None else []
        self.content = content
        self.message_id = message_id

    @property
    def content(self) -> str:
        if len(self._parts) > 1:
            self._parts = ["".join(self._parts)]
        return self._parts[0] if self._parts else ""

    @content.setter
    def content(self, value: str) -> None:
        self._parts = [value] if value else []

    def observe(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "model_step" and isinstance(event.get("step"), dict):
            self.steps.append(event["step"])
        elif kind == "tool_result" and isinstance(event.get("model_step"), dict):
            self.steps.append(event["model_step"])
        elif kind in {"content", "ai_message"}:
            if event.get("delta"):
                self._parts.append(event["delta"])
        elif kind == "content_replace":
            self.content = event.get("content") or ""
        elif kind == "steer_applied":
            self.message_id = event.get("next_assistant_message_id") or self.message_id
            self.steps = []
            self.content = ""

    def save(self, context: dict, stopped: ContextBudgetExceeded) -> None:
        if not context.get("run_id") or not context.get("journal_owner"):
            raise RuntimeError("context budget checkpoint requires an owned run")
        ContextBudgetJournal().checkpoint_context(context, stopped, self)
