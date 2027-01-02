"""Task-scoped instructions and bulk message associations."""
from datetime import timedelta

from sqlalchemy import exists, select
from core.foundation.db.models import ChatMessage
from core.foundation.infra.time import as_utc
from personal_agent.models import PersonalAgent, PersonalMessageTask, PersonalWorkItem

_CLOCK_SLACK = timedelta(hours=1)

def instruction_messages(db, chat_id, task_id, *, exclude=(), limit=None):
    """[(message id, instruction)] of the task's updates, oldest first. The Worker's executor asks every second
    for each running task: two lookups by index, not one condition over both tables."""
    task = db.get(PersonalWorkItem, task_id)
    linked = (select(ChatMessage.created_at, ChatMessage.message_id, PersonalMessageTask.instruction)
        .join(PersonalMessageTask, PersonalMessageTask.message_id == ChatMessage.message_id)
        .where(PersonalMessageTask.work_item_id == task_id, PersonalMessageTask.relation == "update"))
    # SQLite upgrades use metadata reconciliation, so legacy JSON links need a read fallback. An update is
    # never older than its task (with room for clocks that disagree).
    legacy = select(ChatMessage.created_at, ChatMessage.message_id, ChatMessage.content).where(
        ChatMessage.chat_id == chat_id, ChatMessage.role == "user", ChatMessage.chat_seq != task.context_seq,
        ChatMessage.extra_data["work_item_id"].as_string() == task_id,
        ~exists(select(PersonalMessageTask.message_id).where(PersonalMessageTask.message_id == ChatMessage.message_id)).correlate(ChatMessage))
    if task.created_at is not None:
        legacy = legacy.where(ChatMessage.created_at >= as_utc(task.created_at) - _CLOCK_SLACK)
    rows = []
    for query in (linked, legacy):
        if exclude: query = query.where(ChatMessage.message_id.notin_(exclude))
        rows += db.execute(query).all()
    rows.sort(key=lambda row: (row[0], row[1]))
    return [(ident, text) for _, ident, text in rows[:limit]]

def instructions(db, chat_id, task_id, limit=30):
    return [text for _, text in instruction_messages(db, chat_id, task_id)[-limit:]]

def message_links(db, message_ids):
    result = {ident: [] for ident in message_ids}
    if not result: return result
    for link in db.scalars(select(PersonalMessageTask).where(PersonalMessageTask.message_id.in_(message_ids))):
        result[link.message_id].append({"work_item_id": link.work_item_id, "relation": link.relation})
    missing = [ident for ident, links in result.items() if not links]
    for message in db.scalars(select(ChatMessage).where(ChatMessage.message_id.in_(missing))):
        task_id = (message.extra_data or {}).get("work_item_id")
        task = db.get(PersonalWorkItem, task_id) if task_id else None
        if task:
            if db.get(PersonalAgent, task.agent_id).chat_id == message.chat_id:
                result[message.message_id].append({"work_item_id": task.id, "relation": "legacy"})
    return result
