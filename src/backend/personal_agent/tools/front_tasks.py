"""The task tools of the agent's own turn: start, change, stop and read background tasks."""

from typing import Literal

from agentscope.tool._response import ToolChunk
from core.foundation.db.models import ChatMessage
from core.foundation.db.threads import off_loop
from personal_agent.constants import HEARTBEAT_KEY_PREFIX, PROACTIVE_DRAFTS
from personal_agent.context import AgentContext
from personal_agent.tasks import task_ops
from personal_agent.tools.responses import response


def proactive_note(payload, now=None):
    """The last line of a proactive task's goal: which check started it and the period it covers.
    The task sees the goal, not the check's context, and its rules differ by the time of day."""
    import time

    payload = payload or {}
    window, since = payload.get("window"), (payload.get("found") or {}).get("since")
    if window == "idle" and since:
        hours = str(max(1, -int(-((now or time.time()) - since) // 3600)))
        return (
            "This is an idle proactive check: look only at what is new in the last "
            + hours
            + " hours (for mail, since_hours="
            + hours
            + ")."
        )
    return {
        "morning": "This is the morning proactive check.",
        "evening": "This is the evening proactive check.",
        "idle": "This is an idle proactive check: look only at what is new since the last check.",
        "manual": "The user started this proactive check by hand.",
        "audit": "This is the weekly full proactive check, in the evening: look at the mail of the last 14 days "
        "(since_hours=336).",
    }.get(window)


def build_task_tools(access):
    """(pa_task_create, pa_task_update, pa_task_control, pa_task_get), guarded by a TurnAccess."""
    from personal_agent.conversation.router import kinds
    from personal_agent.scheduling import proactive_tasks

    turn, checked, changing, uid = access.turn, access.checked, access.changing, access.user_id

    def attribute(db, task, others, context=False):
        """Link the other messages a task change came from. context: a new task's context also covers them."""
        for trigger in others:
            task_ops.link(db, trigger.message_id, task.id, "related")
            seq = db.get(ChatMessage, trigger.message_id).chat_seq
            if context and (task.context_seq or 0) < seq:
                task.context_seq = seq

    @off_loop
    def pa_task_create(
        goal: str,
        title: str = "",
        related_task_ids: list[str] | None = None,
        from_messages: list[int] | None = None,
    ) -> ToolChunk:
        """Start a background task. goal: a self-contained instruction in the user's language with the
        requirements and the expected result; the task sees only the last few messages. title: a short
        name of at most 20 characters. related_task_ids: existing tasks this new deliverable builds on.
        from_messages: when this turn has numbered inputs, the numbers ([#n]) of the user's messages the task
        comes from; omitted, all of them. Files attached to those messages go to the task."""
        state = turn(changes_tasks=True, beat_ok=True)
        beat = not state.grants.change_tasks
        if beat and state.count >= 1:
            raise PermissionError("A proactive check starts at most one task")
        # The key repeats on a retried turn, so the same task is not started twice.
        # A heartbeat's key marks the task as unattended: its result may stay quiet.
        key = (
            (HEARTBEAT_KEY_PREFIX + "task:" + state.head)
            if beat
            else "turn:" + state.head + ":" + str(state.count)
        )
        if beat and (goal or "").strip():
            # The worker's system prompt is the same for every task (a shared cache prefix), so the
            # rules of a proactive task follow its goal.
            from personal_agent.workspace.prompting import prompt_part

            goal = (goal or "").rstrip() + "\n\n" + prompt_part("task_proactive")
            note = proactive_note(state.triggers[0].payload)
            if note:
                goal += "\n\n" + note
        sources = state.sources(from_messages)
        with changing(state, sources) as (svc, message):
            task = task_ops.create(
                svc,
                message,
                goal,
                key[:100],
                attachments=state.attachments(sources),
                related=related_task_ids or [],
                title=title,
            )
            attribute(svc.db, task, sources[1:], context=True)
            # What a proactive check prepared is the agent's own idea: a task that acts on it asks first.
            if not beat and (
                PROACTIVE_DRAFTS.rstrip("/") in goal
                or kinds.answers_summary(svc.db, state.chat_id, state.messages)
            ):
                proactive_tasks.mark_followup(task)
            result = {"started": True, "task_id": task.id, "title": task.label_text}
        state.count += 1
        return response(result)

    @off_loop
    def pa_task_update(
        task_id: str, instruction: str, from_messages: list[int] | None = None
    ) -> ToolChunk:
        """Continue or change one existing task, including a completed task. Use only for a clear follow-up to its goal or result, never because it is recent or the only task. Read pa_task_get first before updating a task unless the user explicitly selected its ID. instruction: only what applies to this task. from_messages: as for pa_task_create."""
        state = turn(changes_tasks=True)
        sources = state.sources(from_messages)
        selected = state.selected(sources)
        if selected and task_id not in selected:
            # In a turn with several inputs, another message's selection must not block this one.
            raise ValueError(
                "The user selected a different task for these messages; do not redirect them."
                + (
                    " If another input of this turn asks about this task, pass that input's number"
                    " as from_messages."
                    if from_messages is None and len(state.triggers) > 1
                    else ""
                )
            )
        if task_id not in selected and task_id not in state.inspected_tasks:
            raise ValueError(
                "Read pa_task_get first and check that the latest user message continues its goal or result. If unrelated, answer directly or create a new task; if ambiguous, ask the user."
            )
        with changing(state, sources) as (svc, message):
            task = task_ops.update_task(
                svc, message, task_id, instruction, attachments=state.attachments(sources)
            )
            attribute(svc.db, task, sources[1:])
            result = {"updated": True, "status": task.status}
        return response(result)

    @off_loop
    def pa_task_control(task_id: str, action: Literal["pause", "resume", "cancel"]) -> ToolChunk:
        """Pause, resume or cancel one task. Resume never approves a pending action; the user approves
        those in the approval card. Resume applies to waiting tasks; to continue a completed, failed or
        cancelled task, read it and use pa_task_update with the user's follow-up instruction."""
        with changing(turn(changes_tasks=True)) as (svc, message):
            result = {"status": task_ops.control(svc, message, task_id, action).status}
        return response(result)

    @off_loop
    def pa_task_get(task_id: str) -> ToolChunk:
        """Read one task: goal, status, progress, the user's updates and the result."""
        from personal_agent.conversation.associations import instructions

        current = turn()
        with checked(current) as db:
            task = AgentContext(db, uid, chat_id=current.chat_id).tasks.get(task_id)
            state = task.checkpoint or {}
            current.inspected_tasks.add(task_id)
            return response(
                {
                    "title": task.label_text,
                    "goal": task.goal[:4000],
                    "status": task.status,
                    "waiting_reason": task.waiting_reason,
                    "progress": state.get("progress"),
                    "pending_approval": bool(state.get("pending_approval")),
                    "updates": instructions(db, current.chat_id, task.id, 10),
                    "result": (task.result or "")[:12000],
                    "updated": task.updated_at,
                }
            )

    return pa_task_create, pa_task_update, pa_task_control, pa_task_get
