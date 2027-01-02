"""A chat's title: cut from its first question, then written once by the model.

The model call never blocks the answer, and is fenced by a durable claim and by renames.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from core.chat.constants import INIT_COMMANDS
from core.foundation.db import engine as db_engine
from core.foundation.db.models import ChatMessage, ChatSession
from core.foundation.db.threads import run_db
from core.models.completions.summarizer import get_summarizer

logger = logging.getLogger(__name__)


def generate_smart_title(message: str) -> str:
    message = message.strip()
    if not message:
        return "新对话"
    if message in INIT_COMMANDS:
        return "初始化项目指令"
    for delimiter in ("。", "！", "？", ".", "!", "?"):
        if delimiter in message:
            first_sentence = message.split(delimiter)[0] + delimiter
            if len(first_sentence) <= 30:
                return first_sentence
            break
    return message if len(message) <= 20 else message[:20] + "..."


def _swap(db, row: ChatSession, values: dict) -> int:
    """Write *values* only while the title and metadata are still what *row* read."""
    changed = (
        db.query(ChatSession)
        .filter(
            ChatSession.chat_id == row.chat_id,
            ChatSession.user_id == row.user_id,
            ChatSession.title == row.title,
            ChatSession.extra_data == row.extra_data,
            ChatSession.deleted_at.is_(None),
        )
        .update(
            {**values, ChatSession.updated_at: ChatSession.updated_at}, synchronize_session=False
        )
    )
    db.commit()
    return changed


def _claim(chat_id: str, user_id: str, run_id: str) -> str | None:
    with db_engine.SessionLocal() as db:
        row = db.query(ChatSession).filter_by(chat_id=chat_id, user_id=user_id).first()
        if row is None or row.deleted_at is not None:
            return None
        meta = dict(row.extra_data or {})
        if any(
            meta.get(key)
            for key in (
                "title_manually_set",
                "title_generation",
                "fork",
                "automation_run",
                "public_chat_title_set",
            )
        ):
            return None
        messages = (
            db.query(ChatMessage)
            .filter_by(chat_id=chat_id, role="user")
            .order_by(ChatMessage.chat_seq)
            .limit(2)
            .all()
        )
        if len(messages) != 1:
            return None
        question = messages[0].content.strip()
        if not question or question in (*INIT_COMMANDS, "/compact"):
            return None
        claimed = {
            **meta,
            "title_generation": {"run_id": run_id, "status": "pending", "fallback": row.title},
        }
        return question if _swap(db, row, {ChatSession.extra_data: claimed}) else None


def _finish(chat_id: str, user_id: str, run_id: str, title: str | None) -> None:
    # Metadata may change while the auxiliary model is running. Merge a fresh
    # snapshot and compare-and-swap it so a simultaneous rename always wins.
    for _ in range(3):
        with db_engine.SessionLocal() as db:
            row = db.query(ChatSession).filter_by(chat_id=chat_id, user_id=user_id).first()
            if row is None or row.deleted_at is not None:
                return
            meta = dict(row.extra_data or {})
            generation = meta.get("title_generation") or {}
            if generation.get("run_id") != run_id or generation.get("status") != "pending":
                return
            manual = bool(meta.get("title_manually_set")) or row.title != generation.get("fallback")
            status = "superseded" if manual else "completed" if title else "failed"
            updated = {**meta, "title_generation": {**generation, "status": status}}
            values = {ChatSession.extra_data: updated}
            if title and not manual:
                values[ChatSession.title] = title
            if _swap(db, row, values):
                return
    logger.warning("chat_title_update_conflict", extra={"chat_id": chat_id})


async def _generate(chat_id: str, user_id: str, run_id: str, question: str) -> None:
    title = None
    try:
        async with asyncio.timeout(30):
            result = await get_summarizer().summarize_conversation(
                [{"role": "user", "content": question[:8000]}]
            )
        if result:
            title = " ".join(result.split())[:30]
    except Exception as exc:
        # Do not expose the user's prompt, model output or provider credentials.
        logger.warning("chat_title_generation_failed: %s", type(exc).__name__)
    finally:
        await run_db(_finish, chat_id, user_id, run_id, title)


async def schedule_first_title(chat_id: str, user_id: str, run_id: str) -> asyncio.Task | None:
    """Return once a first-message title is claimed; never await the model."""
    if not get_summarizer().enabled:
        return None
    question = await run_db(_claim, chat_id, user_id, run_id)
    if question is None:
        return None
    task = asyncio.create_task(
        _generate(chat_id, user_id, run_id, question), name=f"chat-title:{chat_id}"
    )
    process_state().tasks.add(task)

    def settled(done: asyncio.Task) -> None:
        process_state().tasks.discard(done)
        if not done.cancelled() and done.exception() is not None:
            logger.warning("chat_title_task_failed: %s", type(done.exception()).__name__)

    task.add_done_callback(settled)
    return task


@dataclass
class TitlesState:
    tasks: set[asyncio.Task] = field(default_factory=set)


_STATE = TitlesState()


def process_state() -> TitlesState:
    return _STATE
