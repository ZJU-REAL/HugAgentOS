"""Suspended, model-initiated questions answered by the chat user."""

from __future__ import annotations

import asyncio
import copy
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from core.llm.constants import HUMAN_INTERACTION_IDLE_TTL_S, HUMAN_INTERACTION_MAX_WAIT_SECONDS, MAX_USER_QUESTIONS
from core.llm.runtime import interaction_store
from core.sandbox.constants import STATUS_BLOCKED

_MAX_ID_LEN = 64
_MAX_CUSTOM_LEN = 2000
_RECOMMENDED_SUFFIX = re.compile(r"\s*(?:\((?:recommended|推荐)\)|（(?:recommended|推荐)）)\s*$", re.IGNORECASE)
_STALE_QUESTION_ERR = {"ok": False, "reason": "stale", "error": "该问题已失效"}


class UserQuestionValidationError(ValueError):
    """The model request or browser answer violates the public contract."""


@dataclass
class _PendingQuestion:
    request_id: str
    questions: List[Dict[str, Any]]
    created_at: float
    expires_at: float
    event: asyncio.Event
    loop: asyncio.AbstractEventLoop
    outcome: Optional[str] = None
    answers: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class _ChatQuestions:
    pending: Dict[str, _PendingQuestion] = field(default_factory=dict)
    ui_signals: Optional[asyncio.Queue] = None
    last_ts: float = field(default_factory=time.monotonic)


def _text(value: Any, *, field_name: str, limit: Optional[int] = None, required: bool = False) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise UserQuestionValidationError(f"{field_name} 不能为空")
    if limit is not None and len(text) > limit:
        raise UserQuestionValidationError(f"{field_name} 不能超过 {limit} 个字符")
    return text


def _as_dict(value: Any, *, field_name: str) -> Dict[str, Any]:
    if hasattr(value, "model_dump"):
        value = value.model_dump(exclude_none=True)
    if not isinstance(value, dict):
        raise UserQuestionValidationError(f"{field_name} 必须是对象")
    return value


def normalize_questions(raw_questions: Iterable[Any]) -> List[Dict[str, Any]]:
    """Validate and copy the model-facing question request."""
    questions = list(raw_questions or [])
    if not questions:
        raise UserQuestionValidationError("questions 必须至少包含一个问题")
    if len(questions) > MAX_USER_QUESTIONS:
        raise UserQuestionValidationError(f"questions 一次最多 {MAX_USER_QUESTIONS} 个问题")

    normalized: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for i, raw_value in enumerate(questions):
        raw = _as_dict(raw_value, field_name=f"questions[{i}]")
        qid = _text(raw.get("id"), field_name=f"questions[{i}].id", required=True)
        if qid in seen_ids:
            raise UserQuestionValidationError(f"问题 id 重复: {qid}")
        seen_ids.add(qid)
        question = _text(raw.get("question"), field_name=f"questions[{i}].question", required=True)
        header = _text(raw.get("header"), field_name=f"questions[{i}].header")

        options: List[Dict[str, Any]] = []
        if (raw_options := raw.get("options")) is not None:
            if not isinstance(raw_options, list):
                raise UserQuestionValidationError(f"questions[{i}].options 必须是数组")
            for j, raw_opt_val in enumerate(raw_options):
                opt = _as_dict(raw_opt_val, field_name=f"questions[{i}].options[{j}]")
                label = _text(opt.get("label"), field_name=f"questions[{i}].options[{j}].label", required=True)
                options.append({
                    "id": f"option_{j + 1}",
                    "label": label,
                    "description": _text(opt.get("description"), field_name=f"questions[{i}].options[{j}].description"),
                    "recommended": bool(_RECOMMENDED_SUFFIX.search(label)),
                })

        normalized.append({
            "id": qid, "header": header, "question": question, "options": options,
            "multi_select": bool(raw.get("multi_select", False)) and bool(options),
        })
    return normalized


def _normalize_answers(raw_answers: Iterable[Any], questions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    answers = list(raw_answers or [])
    if len(answers) != len(questions):
        raise UserQuestionValidationError("答案数量必须与问题数量一致")

    normalized: List[Dict[str, Any]] = []
    for i, (raw_value, question) in enumerate(zip(answers, questions)):
        raw = _as_dict(raw_value, field_name=f"answers[{i}]")
        aid = _text(raw.get("id"), field_name=f"answers[{i}].id", required=True)
        if aid != question["id"]:
            raise UserQuestionValidationError("答案 id 或顺序与原问题不一致")

        selected_raw = raw.get("selected", [])
        if not isinstance(selected_raw, list):
            raise UserQuestionValidationError(f"answers[{i}].selected 必须是数组")
        selected = [_text(v, field_name=f"answers[{i}].selected", limit=_MAX_ID_LEN, required=True) for v in selected_raw]
        if len(selected) != len(set(selected)):
            raise UserQuestionValidationError(f"answers[{i}].selected 不能重复")

        option_labels = {o["id"]: o["label"] for o in question["options"]}
        if any(oid not in option_labels for oid in selected):
            raise UserQuestionValidationError(f"answers[{i}] 包含未知选项")
        if not question["multi_select"] and len(selected) > 1:
            raise UserQuestionValidationError(f"answers[{i}] 是单选题")

        custom = _text(raw.get("custom"), field_name=f"answers[{i}].custom", limit=_MAX_CUSTOM_LEN)
        if custom and not question["multi_select"]:
            selected = []
        skipped = bool(raw.get("skipped", False))
        if skipped and (selected or custom):
            raise UserQuestionValidationError("跳过的问题不能同时包含选项或补充文本")
        if not skipped and not selected and not custom:
            raise UserQuestionValidationError("每个问题必须作答或明确跳过")

        entry = {
            "id": aid, "selected": selected,
            "selected_labels": [option_labels[oid] for oid in selected], "skipped": skipped,
        }
        if custom:
            entry["custom"] = custom
        normalized.append(entry)
    return normalized


def _gc_locked(now: float) -> None:
    chats = process_state().CHATS
    for cid in [c for c, s in chats.items() if not s.pending and now - s.last_ts > HUMAN_INTERACTION_IDLE_TTL_S]:
        chats.pop(cid, None)


def _state_locked(chat_id: str) -> _ChatQuestions:
    now = time.monotonic()
    _gc_locked(now)
    state = process_state().CHATS.setdefault(chat_id, _ChatQuestions())
    state.last_ts = now
    return state


def _requested_signal(pending: _PendingQuestion) -> Dict[str, Any]:
    return {
        "event": "requested", "request_id": pending.request_id,
        "questions": copy.deepcopy(pending.questions),
        "created_at": pending.created_at, "expires_at": pending.expires_at,
    }


def _resolved_signal(pending: _PendingQuestion) -> Dict[str, Any]:
    return {"event": "resolved", "request_id": pending.request_id, "outcome": pending.outcome}


def get_ui_queue(chat_id: Optional[str]) -> Optional[asyncio.Queue]:
    if not chat_id:
        return None
    with process_state().LOCK:
        state = process_state().CHATS.get(chat_id)
        return state.ui_signals if state is not None else None


def get_all_pending(chat_id: Optional[str]) -> List[Dict[str, Any]]:
    if not chat_id:
        return []
    with process_state().LOCK:
        state = process_state().CHATS.get(chat_id)
        return [_requested_signal(item) for item in state.pending.values()] if state is not None else []


def has_pending(chat_id: Optional[str]) -> bool:
    if not chat_id:
        return False
    with process_state().LOCK:
        state = process_state().CHATS.get(chat_id)
        return bool(state and state.pending)


def _claim_locked(
    state: _ChatQuestions, pending: _PendingQuestion, *, outcome: str, answers: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    if state.pending.pop(pending.request_id, None) is None:
        return False
    pending.outcome = outcome
    pending.answers = answers or []
    state.last_ts = time.monotonic()

    def notify():
        if state.ui_signals is not None:
            state.ui_signals.put_nowait(_resolved_signal(pending))
        pending.event.set()

    try:
        same_loop = asyncio.get_running_loop() is pending.loop
    except RuntimeError:
        same_loop = False
    notify() if same_loop else pending.loop.call_soon_threadsafe(notify)
    return True


def answer(chat_id: str, request_id: str, answers: Iterable[Any]) -> Dict[str, Any]:
    """Validate and claim a pending request; first valid claimant wins."""
    with process_state().LOCK:
        state = process_state().CHATS.get(chat_id)
        pending = state.pending.get(request_id) if state is not None else None
        if state is None or pending is None:
            return dict(_STALE_QUESTION_ERR)
        try:
            normalized = _normalize_answers(answers, pending.questions)
        except UserQuestionValidationError as exc:
            return {"ok": False, "reason": "bad_answer", "error": str(exc)}
        _claim_locked(state, pending, outcome="answered", answers=normalized)
        return {"ok": True, "outcome": "answered"}


def cancel(chat_id: str, request_id: str) -> Dict[str, Any]:
    """Cancel a pending question from the user interface."""
    with process_state().LOCK:
        state = process_state().CHATS.get(chat_id)
        pending = state.pending.get(request_id) if state is not None else None
        if state is None or pending is None:
            return dict(_STALE_QUESTION_ERR)
        _claim_locked(state, pending, outcome="cancelled")
        return {"ok": True, "outcome": "cancelled"}


async def ask(
    *, chat_id: Optional[str], questions: Iterable[Any],
    interactive: bool = True, timeout: float = HUMAN_INTERACTION_MAX_WAIT_SECONDS,
) -> Dict[str, Any]:
    """Suspend the caller until the browser answers, cancels, or times out."""
    normalized = normalize_questions(questions)
    if not interactive or not chat_id:
        return {"status": STATUS_BLOCKED, "answers": []}

    created_at = time.time()
    pending = _PendingQuestion(
        request_id=uuid.uuid4().hex, questions=normalized, created_at=created_at,
        expires_at=created_at + timeout, event=asyncio.Event(), loop=asyncio.get_running_loop(),
    )
    await interaction_store.register("question", chat_id, pending.request_id, _requested_signal(pending), timeout)
    with process_state().LOCK:
        state = _state_locked(chat_id)
        if state.ui_signals is None:
            state.ui_signals = asyncio.Queue()
        state.pending[pending.request_id] = pending
        state.ui_signals.put_nowait(_requested_signal(pending))

    try:
        decision = await interaction_store.wait("question", chat_id, pending.request_id, pending.event, timeout)
        if decision is not None:
            with process_state().LOCK:
                _claim_locked(state, pending, outcome=decision["outcome"], answers=decision.get("answers"))
    except asyncio.TimeoutError:
        with process_state().LOCK:
            if (st := process_state().CHATS.get(chat_id)) is not None:
                _claim_locked(st, pending, outcome="timeout")
    except asyncio.CancelledError:
        with process_state().LOCK:
            if (st := process_state().CHATS.get(chat_id)) is not None:
                _claim_locked(st, pending, outcome="cancelled")
        raise
    finally:
        with process_state().LOCK:
            _claim_locked(state, pending, outcome="cancelled")
        await interaction_store.remove("question", chat_id, pending.request_id)

    if pending.outcome == "answered":
        return {"status": "answered", "answers": copy.deepcopy(pending.answers)}
    return {"status": pending.outcome or "cancelled", "answers": []}


async def get_all_pending_shared(chat_id):
    return await interaction_store.pending("question", chat_id) if chat_id else []


async def list_pending_chat_ids_shared():
    return await interaction_store.chats("question")


async def answer_shared(chat_id, request_id, answers):
    record = await interaction_store.read("question", chat_id, request_id)
    if record is None:
        return dict(_STALE_QUESTION_ERR)
    try:
        normalized = _normalize_answers(answers, record["info"]["questions"])
    except UserQuestionValidationError as exc:
        return {"ok": False, "reason": "bad_answer", "error": str(exc)}
    claimed = await interaction_store.decide("question", chat_id, request_id, {"outcome": "answered", "answers": normalized})
    return {"ok": True, "outcome": "answered"} if claimed else dict(_STALE_QUESTION_ERR)


async def cancel_shared(chat_id, request_id):
    claimed = await interaction_store.decide("question", chat_id, request_id, {"outcome": "cancelled"})
    return {"ok": True, "outcome": "cancelled"} if claimed else dict(_STALE_QUESTION_ERR)


__all__ = [
    "STATUS_BLOCKED", "UserQuestionValidationError", "answer", "ask", "cancel",
    "get_all_pending", "get_ui_queue", "has_pending", "normalize_questions",
]


@dataclass
class UserQuestionsState:
    LOCK: object = field(default_factory=threading.RLock)
    CHATS: Dict[str, _ChatQuestions] = field(default_factory=dict)


_STATE = UserQuestionsState()


def process_state() -> UserQuestionsState:
    return _STATE
