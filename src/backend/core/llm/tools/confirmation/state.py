"""Local confirmation state, deduplication and session-scoped decisions."""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from core.llm.constants import HUMAN_INTERACTION_IDLE_TTL_S
from core.sandbox.constants import (
    DECISION_ALLOW, DECISION_ALLOW_SESSION, DECISION_CHOICE, DECISION_DENY, DECISION_SKIP,
    KIND_AUTOMATION, KIND_DESIGN_PICK, KIND_LOCAL_CMD, KIND_LOCAL_PATH_PREFIX,
    KIND_MYSPACE, KIND_TOOL_PERMISSION, KIND_TOOL_PREFIX,
)

logger = logging.getLogger(__name__)
_DECISIONS = (DECISION_ALLOW, DECISION_ALLOW_SESSION, DECISION_DENY)
_DECISION_TIMEOUT = "_timeout"
_DESIGN_DECISIONS = (DECISION_CHOICE, DECISION_SKIP)


@dataclass
class _Pending:
    op: str
    logical_path: str
    summary: str
    ts: float
    event: asyncio.Event
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.get_running_loop)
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
class _ChatConfirm:
    pending: Dict[str, _Pending] = field(default_factory=dict)
    key_index: Dict[Tuple[str, ...], str] = field(default_factory=dict)
    session_allows: set[Tuple[str, str, str]] = field(default_factory=set)
    ui_signals: Optional[asyncio.Queue] = None
    last_ts: float = field(default_factory=time.monotonic)


def _session_scope(kind: str, logical_path: str) -> str:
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


def _scope_covers(kind: str, granted: str, logical_path: str) -> bool:
    if kind.startswith(KIND_LOCAL_PATH_PREFIX):
        if not granted:
            return False
        target = os.path.realpath(os.path.expanduser(logical_path or ""))
        return target == granted or target.startswith(granted.rstrip(os.sep) + os.sep)
    if kind == KIND_LOCAL_CMD:
        return bool(granted) and _session_scope(kind, logical_path) == granted
    return True


def _gc(now: float) -> None:
    chats = process_state().CHATS
    for c in [c for c, st in chats.items() if now - st.last_ts > HUMAN_INTERACTION_IDLE_TTL_S and not st.pending]:
        chats.pop(c, None)


def _get_chat(chat_id: str) -> _ChatConfirm:
    return process_state().CHATS.setdefault(chat_id, _ChatConfirm())


def allow_session(chat_id: Optional[str]) -> None:
    """Pre-authorize inbound channel writes for this conversation's explicit scope."""
    if not chat_id:
        return
    with process_state().LOCK:
        st = _get_chat(chat_id)
        st.session_allows.add((KIND_MYSPACE, "", ""))
        st.last_ts = time.monotonic()


def get_ui_queue(chat_id: Optional[str]) -> Optional[asyncio.Queue]:
    """Get the chat's confirmation signal queue without creating it."""
    if not chat_id:
        return None
    with process_state().LOCK:
        st = process_state().CHATS.get(chat_id)
        return st.ui_signals if st is not None else None


def _pending_to_info(cid: str, p: _Pending, *, include_policy: bool = False) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "confirm_id": cid, "op": p.op, "logical_path": p.logical_path,
        "message": p.summary or p.logical_path, "kind": p.kind,
    }
    if include_policy and p.approval_user_id:
        info["_approval_user_id"] = p.approval_user_id
    if p.kind == KIND_DESIGN_PICK and p.payload:
        info["question"] = p.payload.get("question", "")
        info["options"] = p.payload.get("options", [])
    return info


def _live_pending_locked(chat_id: Optional[str]) -> list[tuple[str, _Pending]]:
    if not chat_id:
        return []
    st = process_state().CHATS.get(chat_id)
    if st is None or not st.pending:
        return []
    live = [(cid, p) for cid, p in st.pending.items() if p.decision is None]
    if live:
        st.last_ts = time.monotonic()
    return live


def get_pending(chat_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Return the chat's most recent undecided pending confirmation, or None."""
    with process_state().LOCK:
        if not (live := _live_pending_locked(chat_id)):
            return None
        return _pending_to_info(*max(live, key=lambda kv: kv[1].ts))


def get_all_pending(chat_id: Optional[str]) -> list[Dict[str, Any]]:
    """Return all undecided pending confirmations for the chat in FIFO order."""
    with process_state().LOCK:
        live = _live_pending_locked(chat_id)
        live.sort(key=lambda kv: kv[1].ts)
        return [_pending_to_info(cid, p) for cid, p in live]


def list_pending_chat_ids() -> list[str]:
    with process_state().LOCK:
        return [cid for cid, st in process_state().CHATS.items() if any(p.decision is None for p in st.pending.values())]


def has_pending(chat_id: Optional[str]) -> bool:
    if not chat_id:
        return False
    with process_state().LOCK:
        st = process_state().CHATS.get(chat_id)
        return bool(st and any(p.decision is None for p in st.pending.values()))


def set_decision(
    chat_id: str, confirm_id: str, decision: str, option_id: Optional[str] = None, *, cascade: bool = True,
) -> Dict[str, Any]:
    """Record a user decision and wake the suspended tool coroutine(s)."""
    with process_state().LOCK:
        st = process_state().CHATS.get(chat_id)
        if st is None:
            return {"ok": False, "reason": "stale", "error": "该确认已失效（可能已超时或服务重启）"}
        p = st.pending.get(confirm_id)
        if p is None or p.decision is not None:
            return {"ok": False, "reason": "stale", "error": f"confirm_id 不存在或已过期: {confirm_id}"}
        if p.kind == KIND_DESIGN_PICK:
            if decision not in _DESIGN_DECISIONS:
                return {"ok": False, "reason": "bad_decision", "error": f"非法 decision（design_pick）: {decision}"}
            if decision == DECISION_CHOICE:
                valid_ids = {str(o.get("id")) for o in (p.payload or {}).get("options", [])}
                if not option_id or str(option_id) not in valid_ids:
                    return {"ok": False, "reason": "bad_option", "error": f"非法 option_id: {option_id}"}
                p.choice = str(option_id)
        elif decision not in _DECISIONS:
            return {"ok": False, "reason": "bad_decision", "error": f"非法 decision: {decision}"}
        st.last_ts = time.monotonic()
        p.decision = decision
        op, lp = p.op, p.logical_path
        cascaded: list[str] = []
        wake: list[_Pending] = [p]
        if decision == DECISION_ALLOW_SESSION and cascade:
            granted = _session_scope(p.kind, p.logical_path)
            st.session_allows.add((p.kind, granted, p.approval_user_id or ""))
            for other_cid, op_p in st.pending.items():
                if (
                    other_cid != confirm_id
                    and op_p.decision is None
                    and op_p.kind == p.kind
                    and op_p.kind != KIND_DESIGN_PICK
                    and op_p.approval_user_id == p.approval_user_id
                    and _scope_covers(p.kind, granted, op_p.logical_path)
                ):
                    op_p.decision = DECISION_ALLOW_SESSION
                    wake.append(op_p)
                    cascaded.append(other_cid)
    for pending in wake:
        try:
            same_loop = asyncio.get_running_loop() is pending.loop
        except RuntimeError:
            same_loop = False
        pending.event.set() if same_loop else pending.loop.call_soon_threadsafe(pending.event.set)
    return {"ok": True, "decision": decision, "op": op, "logical_path": lp, "cascaded": cascaded}


def _confirm_enabled(kind: str = KIND_MYSPACE) -> bool:
    try:
        from core.config.settings import settings as _s

        if kind == KIND_AUTOMATION:
            return bool(getattr(_s.sandbox, "automation_write_confirm", True))
        if (
            kind == KIND_LOCAL_CMD
            or kind.startswith(KIND_LOCAL_PATH_PREFIX)
            or kind == KIND_TOOL_PERMISSION
            or kind.startswith(KIND_TOOL_PREFIX)
        ):
            return True
        return bool(_s.sandbox.myspace_write_confirm)
    except Exception:
        return True


def _intercept_message(kind: str, phase: str, op: str, logical_path: str, summary: str) -> str:
    tgt = summary or logical_path
    if kind == KIND_AUTOMATION:
        return {
            "dedup": f"同一定时任务操作（{tgt}）的并发重复调用已由首个调用完成，本次自动跳过——这是正常去重，不是错误，无需重试。",
            "deny": f"用户拒绝了该定时任务操作（{tgt}）。不要重试该操作，请向用户说明已取消，或澄清其真实意图后再操作。",
            "timeout": f"等待用户确认该定时任务操作超时（{tgt}），已放弃未执行。请简短告知用户超时，让其重新发起。",
        }[phase]
    if kind == KIND_LOCAL_CMD or kind.startswith(KIND_LOCAL_PATH_PREFIX):
        return {
            "dedup": f"同一本机操作（{tgt}）的并发重复调用已由首个执行，本次自动跳过，无需重试。",
            "deny": f"用户拒绝了该本机操作（{tgt}）。不要重试，请向用户说明已取消，或澄清其真实意图后再操作。",
            "timeout": f"等待用户确认该本机操作超时（{tgt}），已放弃未执行。请简短告知用户超时。",
        }[phase]
    if kind == KIND_TOOL_PERMISSION or kind.startswith(KIND_TOOL_PREFIX):
        return {
            "dedup": f"同一工具操作（{tgt}）的并发重复调用已由首个执行，本次自动跳过，无需重试。",
            "deny": f"用户拒绝了该工具操作（{tgt}）。不要重试，请向用户说明已取消。",
            "timeout": f"等待用户确认该工具操作超时（{tgt}），已放弃未执行。请简短告知用户超时。",
        }[phase]
    return {
        "dedup": f"同一文件（{logical_path}）的并发重复{op}已由首个调用完成，本次自动跳过以避免重复产物——这是正常去重，不是错误，无需重试。",
        "deny": f"用户拒绝了对「我的空间」的{op}操作（{logical_path}）。不要重试该写入。如确需产物，改写到本次会话的工作目录（相对路径），或向用户澄清意图。",
        "timeout": f"等待用户确认对「我的空间」的{op}操作超时（{logical_path}），已放弃未写入。请简短告知用户超时，让其重新发起或改写到会话工作目录。",
    }[phase]


@dataclass
class State:
    LOCK: object = field(default_factory=threading.RLock)
    CHATS: Dict[str, _ChatConfirm] = field(default_factory=dict)


_STATE = State()


def process_state() -> State:
    return _STATE
