"""Evaluation gate domain rules: input transcript, output parsing, storage, and queries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from core.agent.constants import (
    CAUSE_MODEL_ERROR,
    CAUSE_PARSE_ERROR,
    CAUSE_TIMEOUT,
    CAUSE_TOOL_CALL,
)
from core.agent.one_shot import ModelOutcome  # noqa: F401
from core.chat.constants import (
    EVALUATION_GATE_PENDING_KEY,
    EVALUATION_GATE_STORAGE_KEY,
    VERDICT_LABELS,
)
from core.chat.evaluation import feedback
from core.foundation.config.store import evaluation_gate_options as gate_options
from core.foundation.db.models import ChatMessage, ChatRun, MessageFeedback
from core.foundation.infra.text.json_output import parse_strict_json
from core.foundation.infra.text.text_bounds import clip_text
from core.foundation.infra.time import as_utc, utc_now
from sqlalchemy import func
from sqlalchemy.orm import Session

SOURCE_MODEL = "model"
SOURCE_FALLBACK = "fallback"
REASON_MAX = 20
GATING_GRACE_SECONDS = 10

_HISTORY_MESSAGES = 30
_MESSAGE_CHARS = 800
_TARGET_CHARS = 6000
_FALLBACK_REASONS = {
    CAUSE_TIMEOUT: "判定超时",
    CAUSE_MODEL_ERROR: "判定出错",
    CAUSE_PARSE_ERROR: "判定结果无法解析",
    CAUSE_TOOL_CALL: "判定结果无效",
}
_TRUE = {"true", "yes", "y", "1", "是", "需要", "需要评价"}
_FALSE = {"false", "no", "n", "0", "否", "不需要", "无需评价", "不需要评价"}


def _clip_reason(text: Any) -> str:
    return " ".join(str(text or "").split())[:REASON_MAX]


def result(
    need_evaluation: bool,
    reason: str,
    *,
    source: str,
    cause: Optional[str],
    latency_ms: int,
    decided_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build the payload stored under ``extra_data.evaluation_gate``."""
    return {
        "need_evaluation": bool(need_evaluation),
        "reason": _clip_reason(reason),
        "source": source,
        "cause": cause,
        "latency_ms": max(0, int(latency_ms or 0)),
        "decided_at": as_utc(decided_at or utc_now()).isoformat(),
    }


def fallback(cause: str, latency_ms: int = 0) -> Dict[str, Any]:
    return result(
        True,
        _FALLBACK_REASONS.get(cause, "判定失败"),
        source=SOURCE_FALLBACK,
        cause=cause,
        latency_ms=latency_ms,
    )


class DecisionParseError(ValueError):
    pass


def _as_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value or "").strip().lower()
    return True if text in _TRUE else (False if text in _FALSE else None)


def parse_decision(text: str) -> Dict[str, Any]:
    """Extract ``need_evaluation`` and ``reason`` from model JSON output."""
    payload = parse_strict_json(str(text or ""))
    if not isinstance(payload, dict):
        raise DecisionParseError("model output is not a JSON object")
    need = _as_bool(payload.get("need_evaluation", payload.get("need")))
    if need is None:
        raise DecisionParseError("need_evaluation missing or not a boolean")
    return {"need_evaluation": need, "reason": _clip_reason(payload.get("reason"))}


def resolve_outcome(outcome: ModelOutcome) -> Dict[str, Any]:
    """Convert a model outcome into a persisted gate result; any failure falls back to need_evaluation=True."""
    if outcome.error:
        return fallback(outcome.error, outcome.latency_ms)
    try:
        decided = parse_decision(outcome.text)
    except DecisionParseError:
        return fallback(CAUSE_PARSE_ERROR, outcome.latency_ms)
    return result(
        decided["need_evaluation"],
        decided["reason"],
        source=SOURCE_MODEL,
        cause=None,
        latency_ms=outcome.latency_ms,
    )


def stored_result(gate: Any) -> Optional[Dict[str, Any]]:
    return (
        gate if isinstance(gate, dict) and isinstance(gate.get("need_evaluation"), bool) else None
    )


@dataclass
class TranscriptEntry:
    role: str
    content: str
    message_id: str
    note: str = ""
    is_target: bool = False


def _clip(text: str, limit: int) -> str:
    return clip_text(text, limit, suffix="…（已截断）", rstrip=True)


def _note(verdict: Optional[str], gate: Optional[Dict[str, Any]]) -> str:
    if verdict:
        return f"用户已评价：{VERDICT_LABELS.get(verdict, verdict)}"
    if gate is not None and gate.get("source") == SOURCE_MODEL:
        return "已判定：需要评价" if gate["need_evaluation"] else "已判定：无需评价"
    return ""


def load_transcript(db: Session, chat_id: str, message_id: str) -> List[TranscriptEntry]:
    """Load recent user/assistant messages up to ``message_id`` with prior verdict/gate notes."""
    target = (
        db.query(ChatMessage.chat_seq)
        .filter(ChatMessage.message_id == message_id, ChatMessage.chat_id == chat_id)
        .first()
    )
    if target is None:
        return []
    head = func.substr(ChatMessage.content, 1, _TARGET_CHARS + 1)
    rows = (
        db.query(
            ChatMessage.message_id,
            ChatMessage.role,
            head,
            ChatMessage.extra_data[EVALUATION_GATE_STORAGE_KEY],
        )
        .filter(
            ChatMessage.chat_id == chat_id,
            ChatMessage.role.in_(("user", "assistant")),
            ChatMessage.chat_seq <= target.chat_seq,
        )
        .order_by(ChatMessage.chat_seq.desc())
        .limit(_HISTORY_MESSAGES)
        .all()
    )
    ids = [mid for mid, role, *_ in rows if role == "assistant"]
    verdicts = (
        {
            mid: feedback.effective_verdict(rating, verdict)
            for mid, rating, verdict in db.query(
                MessageFeedback.message_id, MessageFeedback.rating, MessageFeedback.verdict
            ).filter(MessageFeedback.message_id.in_(ids))
        }
        if ids
        else {}
    )
    return [
        TranscriptEntry(
            role=role,
            content=_clip(
                content, _TARGET_CHARS if (is_target := mid == message_id) else _MESSAGE_CHARS
            ),
            message_id=mid,
            note=(
                ""
                if is_target or role != "assistant"
                else _note(verdicts.get(mid), stored_result(gate))
            ),
            is_target=is_target,
        )
        for mid, role, content, gate in reversed(rows)
    ]


def render_entry(index: int, entry: TranscriptEntry) -> str:
    if entry.role == "user":
        return f"[第 {index} 轮 · 用户]\n{entry.content}"
    label = "助手 · 最新这条回答（待判定）" if entry.is_target else "助手"
    note = f"（{entry.note}）" if entry.note else ""
    return f"[第 {index} 轮 · {label}]{note}\n{entry.content}"


def render_transcript(entries: Iterable[TranscriptEntry]) -> List[str]:
    blocks: List[str] = []
    index = 0
    for entry in entries:
        if entry.role == "user" or index == 0:
            index += 1
        blocks.append(render_entry(index, entry))
    return blocks


def build_instruction(principles: str) -> str:
    lines = [principles.strip(), ""] if principles.strip() else []
    lines += [
        "## 输出",
        "对话记录里标注了「用户已评价」「已判定」的旧回答：最新回答与它们是同一个问题、结论没有实质变化时，判定为不需要评价。",
        '不要回答用户的问题，不要调用任何工具。只输出一个 JSON 对象：{"need_evaluation": true 或 false, "reason": "20 字以内"}',
    ]
    return "\n".join(lines)


def build_prompt(blocks: List[str]) -> str:
    return (
        "<conversation>\n" + "\n\n".join(blocks) + "\n</conversation>\n\n"
        "判断用户是否需要评价上面标注为「最新这条回答（待判定）」的回答，只输出 JSON。"
    )


def gate_expected(db: Session, run_id: str) -> bool:
    """Whether a completing run should dispatch an evaluation-gate decision."""
    try:
        if not gate_options.evaluation_gate_options().enabled:
            return False
        return (
            db.query(ChatRun.run_id)
            .filter(ChatRun.run_id == run_id, feedback.evaluable_run_filter())
            .first()
            is not None
        )
    except Exception:  # noqa: BLE001
        return False


@dataclass
class GateState:
    result: Optional[Dict[str, Any]]
    pending: bool

    @property
    def not_needed(self) -> bool:
        return self.result is not None and self.result["need_evaluation"] is False

    def gating(
        self, status: Optional[str], delivered_at: Optional[datetime], window_start: datetime
    ) -> bool:
        return (
            self.result is None
            and self.pending
            and status == "completed"
            and delivered_at is not None
            and as_utc(delivered_at) >= window_start
        )


def gate_state(gate: Any, pending: Any) -> GateState:
    return GateState(
        result=stored_result(gate),
        pending=pending is True or (type(pending) is int and pending == 1),
    )


def gating_window_start(timeout_ms: int, now: Optional[datetime] = None) -> datetime:
    return (now or utc_now()) - timedelta(milliseconds=timeout_ms, seconds=GATING_GRACE_SECONDS)


def _gates(db: Session, message_ids: Iterable[str]) -> Dict[str, GateState]:
    ids = list({mid for mid in message_ids if mid})
    if not ids:
        return {}
    return {
        mid: gate_state(gate, pending)
        for mid, gate, pending in db.query(
            ChatMessage.message_id,
            ChatMessage.extra_data[EVALUATION_GATE_STORAGE_KEY],
            ChatMessage.extra_data[EVALUATION_GATE_PENDING_KEY],
        ).filter(ChatMessage.message_id.in_(ids))
    }


def not_needed_ids(db: Session, message_ids: Iterable[str]) -> set[str]:
    return {mid for mid, state in _gates(db, message_ids).items() if state.not_needed}


def chat_gate_lists(
    db: Session,
    chat_id: str,
    *,
    enabled: bool,
    timeout_ms: int,
    excluded: Iterable[str] = (),
    now: Optional[datetime] = None,
) -> Dict[str, List[str]]:
    """Compute non-overlapping ``not_needed`` and ``gating`` message id lists for a chat."""
    if not enabled:
        return {"not_needed": [], "gating": []}
    window_start = gating_window_start(timeout_ms, now)
    delivered = func.coalesce(ChatRun.completed_at, ChatRun.updated_at)
    runs = (
        db.query(ChatRun.message_id, ChatRun.status, delivered)
        .filter(
            ChatRun.chat_id == chat_id,
            ChatRun.message_id.is_not(None),
            feedback.evaluable_run_filter(),
        )
        .all()
    )
    skip, latest = set(excluded), {}
    for mid, status, at in runs:
        if mid in skip:
            continue
        prev = latest.get(mid)
        if prev is None or (at is not None and (prev[1] is None or as_utc(at) > as_utc(prev[1]))):
            latest[mid] = (status, at)
    states = _gates(db, latest)
    not_needed_list, gating = [], []
    for mid, (status, at) in latest.items():
        if (state := states.get(mid)) is None:
            continue
        if state.not_needed:
            not_needed_list.append(mid)
        elif state.gating(status, at, window_start):
            gating.append(mid)
    return {"not_needed": sorted(not_needed_list), "gating": sorted(gating)}


def latest_run_is(db: Session, message_id: str, run_id: str) -> bool:
    row = (
        db.query(ChatRun.run_id)
        .filter(ChatRun.message_id == message_id)
        .order_by(ChatRun.created_at.desc(), ChatRun.run_id.desc())
        .first()
    )
    return row is not None and row[0] == run_id
