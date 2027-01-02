"""This process's open confirmations, and what "allow for this session" covers."""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from core.agent.constants import HUMAN_INTERACTION_IDLE_TTL_S
from core.foundation.config.settings import settings
from core.workspace.sandbox.constants import (
    DECISION_ALLOW,
    DECISION_ALLOW_SESSION,
    DECISION_CHOICE,
    DECISION_DENY,
    DECISION_SKIP,
    KIND_AUTOMATION,
    KIND_DESIGN_PICK,
    KIND_LOCAL_CMD,
    KIND_LOCAL_PATH_PREFIX,
    KIND_MYSPACE,
    KIND_TOOL_PERMISSION,
    KIND_TOOL_PREFIX,
)

logger = logging.getLogger(__name__)
_DECISIONS = (DECISION_ALLOW, DECISION_ALLOW_SESSION, DECISION_DENY)
_DESIGN_DECISIONS = (DECISION_CHOICE, DECISION_SKIP)


@dataclass
class Pending:
    """One question to the user and the calls that wait for its answer."""

    op: str
    logical_path: str
    summary: str
    ts: float
    decision: Optional[str] = None
    waiters: int = 0
    performed: bool = False
    kind: str = KIND_MYSPACE
    approval_user_id: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None
    choice: Optional[str] = None
    registered: bool = False
    registration_error: Optional[BaseException] = None


@dataclass
class ChatConfirmations:
    """A chat's open questions, and what it allowed for the rest of the session."""

    pending: Dict[str, Pending] = field(default_factory=dict)
    key_index: Dict[Tuple[str, ...], str] = field(default_factory=dict)
    session_allows: set[Tuple[str, str, str]] = field(default_factory=set)
    ui_signals: Optional[asyncio.Queue] = None
    last_ts: float = field(default_factory=time.monotonic)


def is_valid_decision(kind: str, decision: Any) -> bool:
    return decision in (_DESIGN_DECISIONS if kind == KIND_DESIGN_PICK else _DECISIONS)


def session_scope(kind: str, logical_path: str) -> str:
    """What "allow for this session" covers: a directory, a program, or everything of the kind."""
    if kind.startswith(KIND_LOCAL_PATH_PREFIX):
        resolved = os.path.realpath(os.path.expanduser(logical_path or ""))
        return os.path.dirname(resolved) or resolved
    if kind == KIND_LOCAL_CMD:
        try:
            parts = shlex.split(logical_path or "")
        except ValueError:
            parts = (logical_path or "").split()
        return parts[0] if parts else ""
    return ""


def scope_covers(kind: str, granted: str, logical_path: str) -> bool:
    if kind.startswith(KIND_LOCAL_PATH_PREFIX):
        if not granted:
            return False
        target = os.path.realpath(os.path.expanduser(logical_path or ""))
        return target == granted or target.startswith(granted.rstrip(os.sep) + os.sep)
    if kind == KIND_LOCAL_CMD:
        return bool(granted) and session_scope(kind, logical_path) == granted
    return True


def forget_idle(now: float) -> None:
    chats = process_state().CHATS
    for c in [
        c
        for c, st in chats.items()
        if now - st.last_ts > HUMAN_INTERACTION_IDLE_TTL_S and not st.pending
    ]:
        chats.pop(c, None)


def chat_state(chat_id: str) -> ChatConfirmations:
    return process_state().CHATS.setdefault(chat_id, ChatConfirmations())


def allow_session(chat_id: Optional[str]) -> None:
    """Pre-authorize inbound channel writes for this conversation's explicit scope."""
    if not chat_id:
        return
    with process_state().LOCK:
        st = chat_state(chat_id)
        st.session_allows.add((KIND_MYSPACE, "", ""))
        st.last_ts = time.monotonic()


def get_ui_queue(chat_id: Optional[str]) -> Optional[asyncio.Queue]:
    """Get the chat's confirmation signal queue without creating it."""
    if not chat_id:
        return None
    with process_state().LOCK:
        st = process_state().CHATS.get(chat_id)
        return st.ui_signals if st is not None else None


def describe(cid: str, p: Pending, *, include_policy: bool = False) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "confirm_id": cid,
        "op": p.op,
        "logical_path": p.logical_path,
        "message": p.summary or p.logical_path,
        "kind": p.kind,
    }
    if include_policy and p.approval_user_id:
        info["_approval_user_id"] = p.approval_user_id
    if p.kind == KIND_DESIGN_PICK and p.payload:
        info["question"] = p.payload.get("question", "")
        info["options"] = p.payload.get("options", [])
    return info


def has_pending(chat_id: Optional[str]) -> bool:
    if not chat_id:
        return False
    with process_state().LOCK:
        st = process_state().CHATS.get(chat_id)
        return bool(st and any(p.decision is None for p in st.pending.values()))


def confirm_enabled(kind: str = KIND_MYSPACE) -> bool:
    try:
        if kind == KIND_AUTOMATION:
            return bool(settings.sandbox.automation_write_confirm)
        if (
            kind == KIND_LOCAL_CMD
            or kind.startswith(KIND_LOCAL_PATH_PREFIX)
            or kind == KIND_TOOL_PERMISSION
            or kind.startswith(KIND_TOOL_PREFIX)
        ):
            return True
        return bool(settings.sandbox.myspace_write_confirm)
    except Exception:
        return True


@dataclass
class State:
    LOCK: object = field(default_factory=threading.RLock)
    CHATS: Dict[str, ChatConfirmations] = field(default_factory=dict)


_STATE = State()


def process_state() -> State:
    return _STATE
