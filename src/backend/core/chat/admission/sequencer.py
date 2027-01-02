"""Transactional per-chat sequencing and main-run admission."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.chat.messages import inflight
from core.chat.messages.limits import clamp_message_content
from core.chat.service import ChatService
from core.foundation.auth.scoped_access.api_key_runs import bind_request_key, require_admission_key
from core.foundation.db.models import ChatMessage, ChatRun, ChatSession
from core.foundation.db.models.chat import reserve_chat_sequences
from core.foundation.db.reserved_chats import runtime_chat
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

MAIN_WRITER_SLOT = "main"


@dataclass(frozen=True)
class ActiveRunRef:
    run_id: str
    message_id: str
    status: str


@dataclass(frozen=True)
class AcceptedChatRun:
    run: ChatRun
    user_message: ChatMessage


@dataclass(frozen=True)
class _Admission:
    """One run being accepted: its identity, and what both of its rows carry."""

    chat_id: str
    user_id: str
    run_id: str
    assistant_message_id: str
    request_payload: Dict[str, Any]
    model: Optional[str]
    now: datetime


class ChatBusyError(RuntimeError):
    """The chat already has a durable main writer."""

    def __init__(self, active_run: ActiveRunRef):
        self.active_run = active_run
        super().__init__(f"chat already has active run {active_run.run_id}")


class ChatSequencer:
    """Allocate chat order and accept/release the single main writer."""

    def __init__(self, db: Session):
        self.db = db

    def _recount(self, chat_id: str, now: datetime, *, touch_last_message: bool = False) -> None:
        self.db.flush()
        remaining = (
            self.db.query(func.count(ChatMessage.message_id))
            .filter(ChatMessage.chat_id == chat_id, ChatMessage.role != "system")
            .scalar()
        )
        values: Dict[str, Any] = {"message_count": remaining, "updated_at": now}
        if touch_last_message:
            values["last_message_at"] = now
        self.db.execute(update(ChatSession).where(ChatSession.chat_id == chat_id).values(**values))

    def get_active_run(self, chat_id: str) -> Optional[ActiveRunRef]:
        run = (
            self.db.query(ChatRun)
            .filter(ChatRun.chat_id == chat_id, ChatRun.writer_slot == MAIN_WRITER_SLOT)
            .order_by(ChatRun.created_at.desc(), ChatRun.run_id.desc())
            .first()
        )
        return None if run is None else ActiveRunRef(run.run_id, run.message_id, run.status)

    def _delete_from(self, chat_id: str, chat_seq: int) -> int:
        """Drop the tail a rewrite replaces, with any summary that was built on it.

        The session row is locked by now. A turn that is committing holds its answer's row and
        waits for the session: it is refused here instead of being waited for while deleting.
        """
        active = self.get_active_run(chat_id)
        if active is not None:
            raise ChatBusyError(active)
        ChatService(self.db).invalidate_compaction_lineage_for_rewrite(
            chat_id, rewritten_seq=chat_seq
        )
        self.db.flush()
        return (
            self.db.query(ChatMessage)
            .filter(ChatMessage.chat_id == chat_id, ChatMessage.chat_seq >= chat_seq)
            .delete(synchronize_session=False)
        )

    @contextmanager
    def _admitting(
        self, chat_id: str, user_id: str, request_payload: Dict[str, Any], model: Optional[str]
    ):
        """One admission transaction; the body commits. Losing the writer slot is "busy"."""
        now = datetime.now(timezone.utc)
        try:
            bound = bind_request_key(request_payload, user_id)
            require_admission_key(self.db, bound, user_id, now)
            yield _Admission(
                chat_id=chat_id,
                user_id=user_id,
                run_id=f"run_{uuid.uuid4().hex[:16]}",
                assistant_message_id=f"msg_{uuid.uuid4().hex[:16]}",
                request_payload=bound,
                model=model,
                now=now,
            )
        except IntegrityError as exc:
            self.db.rollback()
            winner = self.get_active_run(chat_id)
            if winner is not None:
                raise ChatBusyError(winner) from exc
            raise
        except Exception:
            self.db.rollback()
            raise

    @staticmethod
    def _run_rows(
        admission: _Admission, user_message: ChatMessage, assistant_chat_seq: int
    ) -> tuple[ChatRun, ChatMessage]:
        """The pending run and the empty assistant row it will write."""
        run = ChatRun(
            run_id=admission.run_id,
            chat_id=admission.chat_id,
            user_id=admission.user_id,
            message_id=admission.assistant_message_id,
            user_message_id=user_message.message_id,
            user_chat_seq=user_message.chat_seq,
            assistant_chat_seq=assistant_chat_seq,
            writer_slot=MAIN_WRITER_SLOT,
            status="pending",
            request_payload=dict(admission.request_payload or {}),
            last_event_offset=0,
            created_at=admission.now,
        )
        assistant = inflight.new_assistant_row(
            message_id=admission.assistant_message_id,
            chat_id=admission.chat_id,
            chat_seq=assistant_chat_seq,
            run_id=admission.run_id,
            model=admission.model,
            created_at=admission.now,
        )
        return run, assistant

    def _commit_new_user_turn(
        self,
        admission: _Admission,
        user_content: str,
        *,
        first_seq: int,
        user_extra_data: Optional[Dict[str, Any]],
        on_accept=None,
    ) -> AcceptedChatRun:
        user_message = ChatMessage(
            message_id=f"msg_{uuid.uuid4().hex[:16]}",
            chat_id=admission.chat_id,
            chat_seq=first_seq,
            role="user",
            content=clamp_message_content(user_content),
            model=admission.model,
            extra_data=dict(user_extra_data or {}),
            created_at=admission.now,
        )
        run, assistant = self._run_rows(admission, user_message, first_seq + 1)
        self.db.add_all((user_message, assistant, run))
        if on_accept is not None:
            on_accept(self.db, run)
        self._recount(admission.chat_id, admission.now, touch_last_message=True)
        self.db.commit()
        self.db.refresh(run)
        return AcceptedChatRun(run=run, user_message=user_message)

    def _require_writable(self, chat_id: str, user_id: str) -> None:
        service = ChatService(self.db)
        resolve = (
            service.get_runtime_session_with_access
            if runtime_chat(chat_id)
            else service.get_session_with_access
        )
        access = resolve(chat_id, user_id)
        if access is None or access[1] not in ("admin", "edit"):
            raise PermissionError("Conversation is not writable")

    def accept_main_run(
        self,
        *,
        chat_id: str,
        user_id: str,
        user_content: str,
        request_payload: Dict[str, Any],
        model: Optional[str] = None,
        on_accept=None,
        user_extra_data: Optional[Dict[str, Any]] = None,
    ) -> AcceptedChatRun:
        """Commit the user input and pending run in one transaction."""
        with self._admitting(chat_id, user_id, request_payload, model) as admission:
            # Atomic allocator UPDATE first so SQLite serializes concurrent admission.
            first_seq = reserve_chat_sequences(self.db, chat_id, count=2)
            self._require_writable(chat_id, user_id)
            return self._commit_new_user_turn(
                admission,
                user_content,
                first_seq=first_seq,
                user_extra_data=user_extra_data,
                on_accept=on_accept,
            )

    def _user_message(self, message_id: str, chat_id: str) -> Optional[ChatMessage]:
        message = self.db.get(ChatMessage, message_id)
        if message is None or message.chat_id != chat_id or message.role != "user":
            return None
        return message

    def _drop_answer(
        self, user_message: ChatMessage, boundary_message_id: Optional[str], chat_seq: int
    ) -> None:
        """Delete the answer a rerun replaces, and everything after it."""
        chat_id = user_message.chat_id
        boundary = self.db.get(ChatMessage, boundary_message_id) if boundary_message_id else None
        if boundary is None or boundary.chat_id != chat_id or boundary.chat_seq != chat_seq:
            raise ValueError("rewrite boundary is no longer valid")
        if chat_seq <= user_message.chat_seq:
            raise ValueError("rewrite boundary must follow the user anchor")
        if not self._delete_from(chat_id, chat_seq):
            raise ValueError("rewrite boundary no longer exists")

    def accept_existing_user_run(
        self,
        *,
        chat_id: str,
        user_id: str,
        user_message_id: str,
        request_payload: Dict[str, Any],
        delete_from_message_id: Optional[str] = None,
        delete_from_chat_seq: Optional[int] = None,
        user_extra_patch: Optional[Dict[str, Any]] = None,
        model: Optional[str] = None,
    ) -> AcceptedChatRun:
        """Accept a run anchored to an existing user message."""
        with self._admitting(chat_id, user_id, request_payload, model) as admission:
            assistant_seq = reserve_chat_sequences(self.db, chat_id, owner_user_id=user_id)
            user_message = self._user_message(user_message_id, chat_id)
            if user_message is None:
                raise ValueError("existing user message is not a valid run anchor")
            if delete_from_chat_seq is not None:
                self._drop_answer(user_message, delete_from_message_id, delete_from_chat_seq)
            if user_extra_patch:
                user_message.extra_data = {**(user_message.extra_data or {}), **user_extra_patch}
            if model:
                user_message.model = model
            run, assistant = self._run_rows(
                replace(admission, model=user_message.model), user_message, assistant_seq
            )
            self.db.add_all((run, assistant))
            self._recount(chat_id, admission.now)
            self.db.commit()
            self.db.refresh(run)
            return AcceptedChatRun(run=run, user_message=user_message)

    def accept_replacement_user_run(
        self,
        *,
        chat_id: str,
        user_id: str,
        target_user_message_id: str,
        delete_from_chat_seq: int,
        user_content: str,
        request_payload: Dict[str, Any],
        model: Optional[str] = None,
        user_extra_data: Optional[Dict[str, Any]] = None,
    ) -> AcceptedChatRun:
        """Atomically replace a user turn, delete its tail, and accept a run."""
        with self._admitting(chat_id, user_id, request_payload, model) as admission:
            first_seq = reserve_chat_sequences(self.db, chat_id, count=2, owner_user_id=user_id)
            target = self._user_message(target_user_message_id, chat_id)
            if target is None or target.chat_seq != delete_from_chat_seq:
                raise ValueError("replacement target is no longer a valid user message")
            self._delete_from(chat_id, delete_from_chat_seq)
            return self._commit_new_user_turn(
                admission, user_content, first_seq=first_seq, user_extra_data=user_extra_data
            )

    def abandon_pending_run(self, run_id: str, *, reason: str) -> bool:
        """Release an accepted run when preparation/launch fails synchronously."""
        self.db.rollback()
        released = (
            self.db.query(ChatRun)
            .filter(ChatRun.run_id == run_id, ChatRun.status == "pending")
            .update(
                {
                    "status": "failed",
                    "writer_slot": None,
                    "error_message": (reason or "run launch failed")[:1000],
                    "completed_at": datetime.now(timezone.utc),
                },
                synchronize_session=False,
            )
        )
        self.db.commit()
        return bool(released)
