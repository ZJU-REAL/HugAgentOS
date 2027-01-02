"""Reconstruct active command events at the persisted-history boundary."""

from core.foundation.db.models import ChatRun
from core.foundation.db.models.command import CommandTask
from core.foundation.harness.constants import KIND_REMINDER, POLICY_NEVER
from core.workspace.sandbox.commands.store import view


def notice_text(rows):
    facts = [
        "[Background command completion]",
        "Handle each completion once. If its terminal result is already in this conversation, do not handle it or reply again.",
        "Otherwise read the task with write_stdin, then continue the original request. Do not restart these commands.",
    ]
    facts.extend(
        f"task_id={r['task_id']} status={r['status']} exit_code={r['exit_code']}" for r in rows
    )
    return "\n".join(facts)


def completion_metadata(prompt, item_id):
    """Session-context metadata of a completion notice, keyed for a message row."""
    from core.agent.constants import SESSION_CONTEXT_META_KEY
    from core.agent.context.items import make_text_context_item, session_context_metadata

    item = make_text_context_item(
        prompt,
        item_id=item_id,
        kind=KIND_REMINDER,
        origin="harness:command_completion",
        trust="system",
        created_seq=0,
        priority=950,
        token_budget=4000,
        truncation_policy=POLICY_NEVER,
    )
    return {SESSION_CONTEXT_META_KEY: session_context_metadata(item)}


def completion_context(row):
    """One stable sideband record per completed command, never a chat row."""
    event_id = "command_event_" + row["task_id"]
    prompt = notice_text([row])
    return {
        "message_id": event_id,
        "role": "user",
        "content": prompt,
        **completion_metadata(prompt, event_id),
        "extra_data": {"hidden_in_chat": True, "system_wake": "command_finish"},
    }


def append_active_completions(db, chat_id, history):
    """Preserve delivered sideband facts when steering rebuilds a live snapshot."""
    rows = (
        db.query(CommandTask)
        .join(ChatRun, CommandTask.notice_run_id == ChatRun.run_id)
        .filter(
            CommandTask.chat_id == chat_id,
            CommandTask.notice_status == "delivered",
            CommandTask.delivery_mode == "boundary",
            ChatRun.chat_id == chat_id,
            ChatRun.user_id == CommandTask.user_id,
            ChatRun.status.in_(("pending", "running")),
            ChatRun.writer_slot == "main",
        )
        .order_by(CommandTask.task_id)
        .all()
    )
    existing = {message.get("message_id") for message in history}
    events = [
        completion_context(view(row))
        for row in rows
        if "command_event_" + row.task_id not in existing
    ]
    return [*history, *events]
