"""Transactional per-chat sequencing and main-run admission."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.chat import inflight
from core.chat.limits import clamp_message_content
from core.db.models import ChatMessage, ChatRun, ChatSession
from core.db.models.chat import reserve_chat_sequences
from core.runs.constants import FINISH_STATUSES, LIVE_STATUSES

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
        from core.chat.service import ChatService

        ChatService(self.db)._invalidate_compaction_lineage_for_rewrite(chat_id, rewritten_seq=chat_seq)
        self.db.flush()
        return (
            self.db.query(ChatMessage)
            .filter(ChatMessage.chat_id == chat_id, ChatMessage.chat_seq >= chat_seq)
            .delete(synchronize_session=False)
        )

    def _run_admission_tx(
        self,
        chat_id: str,
        user_id: str,
        request_payload: Dict[str, Any],
        body: Callable[[datetime, str, str, Dict[str, Any]], AcceptedChatRun],
    ) -> AcceptedChatRun:
        now = datetime.now(timezone.utc)
        run_id = f"run_{uuid.uuid4().hex[:16]}"
        assistant_message_id = f"msg_{uuid.uuid4().hex[:16]}"
        try:
            from core.auth.api_key_runs import bind_request_key, require_admission_key

            bound = bind_request_key(request_payload, user_id)
            require_admission_key(self.db, bound, user_id, now)
            return body(now, run_id, assistant_message_id, bound)
        except IntegrityError as exc:
            self.db.rollback()
            winner = self.get_active_run(chat_id)
            if winner is not None:
                raise ChatBusyError(winner) from exc
            raise
        except Exception:
            self.db.rollback()
            raise

    def _make_run_pair(
        self,
        *,
        run_id: str,
        chat_id: str,
        user_id: str,
        assistant_message_id: str,
        user_message_id: str,
        user_chat_seq: int,
        assistant_chat_seq: int,
        request_payload: Dict[str, Any],
        model: Optional[str],
        now: datetime,
    ) -> tuple[ChatRun, ChatMessage]:
        run = ChatRun(
            run_id=run_id, chat_id=chat_id, user_id=user_id,
            message_id=assistant_message_id, user_message_id=user_message_id,
            user_chat_seq=user_chat_seq, assistant_chat_seq=assistant_chat_seq,
            writer_slot=MAIN_WRITER_SLOT, status="pending",
            request_payload=dict(request_payload or {}), last_event_offset=0, created_at=now,
        )
        assistant = inflight.new_assistant_row(
            message_id=assistant_message_id, chat_id=chat_id, chat_seq=assistant_chat_seq,
            run_id=run_id, model=model, created_at=now,
        )
        return run, assistant

    def _commit_new_user_turn(
        self,
        *,
        chat_id: str,
        user_id: str,
        user_content: str,
        request_payload: Dict[str, Any],
        first_seq: int,
        run_id: str,
        assistant_message_id: str,
        model: Optional[str],
        user_extra_data: Optional[Dict[str, Any]],
        now: datetime,
        on_accept=None,
    ) -> AcceptedChatRun:
        user_message = ChatMessage(
            message_id=f"msg_{uuid.uuid4().hex[:16]}", chat_id=chat_id, chat_seq=first_seq,
            role="user", content=clamp_message_content(user_content), model=model,
            extra_data=dict(user_extra_data or {}), created_at=now,
        )
        run, assistant = self._make_run_pair(
            run_id=run_id, chat_id=chat_id, user_id=user_id,
            assistant_message_id=assistant_message_id, user_message_id=user_message.message_id,
            user_chat_seq=first_seq, assistant_chat_seq=first_seq + 1,
            request_payload=request_payload, model=model, now=now,
        )
        self.db.add_all((user_message, assistant, run))
        if on_accept is not None:
            on_accept(self.db, run)
        self._recount(chat_id, now, touch_last_message=True)
        self.db.commit()
        self.db.refresh(user_message)
        self.db.refresh(run)
        return AcceptedChatRun(run=run, user_message=user_message)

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
        def _body(now: datetime, run_id: str, assistant_id: str, bound: Dict[str, Any]) -> AcceptedChatRun:
            # Atomic allocator UPDATE first so SQLite serializes concurrent admission.
            first_seq = reserve_chat_sequences(self.db, chat_id, count=2)
            from core.chat.service import ChatService
            from core.db.reserved_chats import runtime_chat
            service = ChatService(self.db)
            access = (service.get_runtime_session_with_access if runtime_chat(chat_id)
                      else service.get_session_with_access)(chat_id, user_id)
            if access is None or access[1] not in ("admin", "edit"):
                raise PermissionError("Conversation is not writable")
            return self._commit_new_user_turn(
                chat_id=chat_id, user_id=user_id, user_content=user_content,
                request_payload=bound, first_seq=first_seq, run_id=run_id,
                assistant_message_id=assistant_id, model=model,
                user_extra_data=user_extra_data, now=now, on_accept=on_accept,
            )

        return self._run_admission_tx(chat_id, user_id, request_payload, _body)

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
        def _body(now: datetime, run_id: str, assistant_id: str, bound: Dict[str, Any]) -> AcceptedChatRun:
            assistant_seq = reserve_chat_sequences(self.db, chat_id, owner_user_id=user_id)
            user_message = self.db.get(ChatMessage, user_message_id)
            if user_message is None or user_message.chat_id != chat_id or user_message.role != "user":
                raise ValueError("existing user message is not a valid run anchor")
            if delete_from_chat_seq is not None:
                boundary = self.db.get(ChatMessage, delete_from_message_id) if delete_from_message_id else None
                if boundary is None or boundary.chat_id != chat_id or boundary.chat_seq != delete_from_chat_seq:
                    raise ValueError("rewrite boundary is no longer valid")
                if delete_from_chat_seq <= user_message.chat_seq:
                    raise ValueError("rewrite boundary must follow the user anchor")
                if not self._delete_from(chat_id, delete_from_chat_seq):
                    raise ValueError("rewrite boundary no longer exists")
            if user_extra_patch:
                user_message.extra_data = {**(user_message.extra_data or {}), **user_extra_patch}
            if model:
                user_message.model = model
            run, assistant = self._make_run_pair(
                run_id=run_id, chat_id=chat_id, user_id=user_id,
                assistant_message_id=assistant_id, user_message_id=user_message.message_id,
                user_chat_seq=user_message.chat_seq, assistant_chat_seq=assistant_seq,
                request_payload=bound, model=user_message.model, now=now,
            )
            self.db.add_all((run, assistant))
            self._recount(chat_id, now)
            self.db.commit()
            self.db.refresh(run)
            return AcceptedChatRun(run=run, user_message=user_message)

        return self._run_admission_tx(chat_id, user_id, request_payload, _body)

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
        def _body(now: datetime, run_id: str, assistant_id: str, bound: Dict[str, Any]) -> AcceptedChatRun:
            first_seq = reserve_chat_sequences(self.db, chat_id, count=2, owner_user_id=user_id)
            target = self.db.get(ChatMessage, target_user_message_id)
            if (
                target is None
                or target.chat_id != chat_id
                or target.role != "user"
                or target.chat_seq != delete_from_chat_seq
            ):
                raise ValueError("replacement target is no longer a valid user message")
            self._delete_from(chat_id, delete_from_chat_seq)
            return self._commit_new_user_turn(
                chat_id=chat_id, user_id=user_id, user_content=user_content,
                request_payload=bound, first_seq=first_seq, run_id=run_id,
                assistant_message_id=assistant_id, model=model,
                user_extra_data=user_extra_data, now=now,
            )

        return self._run_admission_tx(chat_id, user_id, request_payload, _body)

    def _cas_run(self, run_id: str, status_filter: Any, values: Dict[str, Any]) -> bool:
        affected = (
            self.db.query(ChatRun)
            .filter(ChatRun.run_id == run_id, status_filter)
            .update(values, synchronize_session=False)
        )
        self.db.commit()
        return bool(affected)

    def mark_running(self, run_id: str) -> bool:
        """CAS a durably accepted run from pending to running."""
        return self._cas_run(run_id, ChatRun.status == "pending", {"status": "running", "started_at": datetime.now(timezone.utc)})

    def release_writer(self, run_id: str, *, terminal_status: str) -> bool:
        """CAS a live run to terminal and release its unique writer slot."""
        if terminal_status not in FINISH_STATUSES:
            raise ValueError(f"not a terminal status: {terminal_status}")
        return self._cas_run(
            run_id, ChatRun.status.in_(LIVE_STATUSES),
            {"status": terminal_status, "writer_slot": None, "completed_at": datetime.now(timezone.utc)},
        )

    def abandon_pending_run(self, run_id: str, *, reason: str) -> bool:
        """Release an accepted run when preparation/launch fails synchronously."""
        self.db.rollback()
        return self._cas_run(
            run_id, ChatRun.status == "pending",
            {
                "status": "failed",
                "writer_slot": None,
                "error_message": (reason or "run launch failed")[:1000],
                "completed_at": datetime.now(timezone.utc),
            },
        )
