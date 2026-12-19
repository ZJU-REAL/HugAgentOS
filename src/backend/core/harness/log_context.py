"""Shared helpers for call logs: ids, truncation and the current log scope."""
from __future__ import annotations
import json
import uuid
import weakref
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, Optional
from sqlalchemy.orm import Session
from core.db.models import LocalUser, UserShadow
from core.harness.constants import REDACT_FIELDS
from core.infra.data_masking import mask_sensitive_data
from core.infra.logging import chat_id_var, run_id_var, trace_id_var, user_id_var
from core.infra.logging import get_logger
logger = get_logger(__name__)

def new_id() -> str:
    return uuid.uuid4().hex


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def truncate_log_text(text: Optional[str], limit: int) -> tuple[Optional[str], bool]:
    if text is None:
        return None, False
    if not isinstance(text, str):
        text = str(text)
    raw = text.encode("utf-8", errors="ignore")
    if len(raw) <= limit:
        return text, False
    return raw[:limit].decode("utf-8", errors="ignore") + "\n…[truncated]", True


def truncate_json(payload: Any, limit: int) -> tuple[Any, bool]:
    if payload is None:
        return None, False
    try:
        encoded = json.dumps(payload, ensure_ascii=False, default=str).encode(
            "utf-8", errors="ignore"
        )
    except Exception:
        return {"_repr": str(payload)[:limit]}, True
    if len(encoded) <= limit:
        return payload, False
    preview = encoded[: limit // 2].decode("utf-8", errors="ignore")
    return {"_truncated": True, "_preview": preview}, True


def context_ids() -> Dict[str, str]:
    return {
        "trace_id": trace_id_var.get() or "",
        "user_id": user_id_var.get() or "",
        "chat_id": chat_id_var.get() or "",
    }


class _TurnUserName:
    """The display name resolved for one turn's log rows, shared by every copy of its context.

    Installed at turn start; the first log row of the turn fills it (in whichever thread it
    is written) and every later row of that turn reads it back. Sub-agents run in an empty
    context, so their rows find it through the run id they carry (``_run_user_names``).
    """

    __slots__ = ("resolved", "__weakref__")

    def __init__(self) -> None:
        self.resolved: tuple[str, Optional[str]] | None = None  # (user_id, name)


_turn_user_name: ContextVar[Optional[_TurnUserName]] = ContextVar("log_turn_user_name", default=None)
# run id → the current turn's holder; an entry lives exactly as long as that turn's context.
_run_user_names: "weakref.WeakValueDictionary[str, _TurnUserName]" = weakref.WeakValueDictionary()


def fetch_username(db: Session, user_id: str, run_id: Optional[str] = None) -> Optional[str]:
    """The "user name" used in logs: prefer the local account display name
    (nickname → real_name), fall back to the login account username.

    When the audit log panel shows this column, operators should see a
    recognizable person name (e.g. "张三"), not the login account (e.g.
    "zhangsan01") — the latter would not match the display names shown
    elsewhere in the UI.

    Within a turn the name is looked up once, by the turn's first log row; rows
    written outside the turn's context (a sub-agent's) find it by ``run_id``.
    """
    if not user_id:
        return None
    turn = _turn_user_name.get() or (_run_user_names.get(run_id) if run_id else None)
    resolved = turn.resolved if turn is not None else None
    if resolved is not None and resolved[0] == user_id:
        return resolved[1]
    name, found = _lookup_username(db, user_id)
    if turn is not None and found:
        turn.resolved = (user_id, name)
    return name


def _lookup_username(db: Session, user_id: str) -> tuple[Optional[str], bool]:
    """``(name, answered)``; ``answered`` is False when the lookup itself failed."""
    try:
        row = (
            db.query(UserShadow, LocalUser)
            .outerjoin(LocalUser, LocalUser.user_id == UserShadow.user_id)
            .filter(UserShadow.user_id == user_id)
            .one_or_none()
        )
        if not row:
            return None, True
        from core.auth.user_profile import profile_fields

        shadow, local = row
        profile = profile_fields(shadow, local)
        return profile["nickname"] or profile["real_name"] or shadow.username, True
    except Exception as exc:  # noqa: BLE001
        logger.debug("username_lookup_failed", user_id=user_id, error=str(exc))
        return None, False


@contextmanager
def subagent_scope(subagent_log_id: Optional[str], source: str = "subagent") -> Iterator[None]:
    tok_id = subagent_log_id_var.set(subagent_log_id)
    tok_src = source_var.set(source)
    try:
        yield
    finally:
        subagent_log_id_var.reset(tok_id)
        source_var.reset(tok_src)


def set_current_message_id(message_id: str) -> None:
    """Open the log scope of one turn: its assistant message and its user's display name."""
    current_message_id.set(message_id or "")
    turn = _TurnUserName()
    _turn_user_name.set(turn)
    run_id = run_id_var.get()
    if run_id:
        _run_user_names[run_id] = turn


def current_subagent_log_id() -> Optional[str]:
    return subagent_log_id_var.get()


def current_source() -> str:
    return source_var.get() or "main_agent"


def effective_status(declared: Optional[str], result: Any) -> str:
    """声明的状态优先，但"成功"要经得起载荷检验。

    只认**顶层** error，且只认 dict / 能解析成 dict 的 JSON 串——正文里出现 error 字样的
    正常内容（比如搜到一篇讲错误码的网页）不该被误判成故障。
    """
    status = declared or "success"
    if status != "success":
        return status
    from core.chat.tool_log import _payload_carries_error

    return "failed" if _payload_carries_error(result) else "success"


def sanitize_tool_args(value: Any) -> Any:
    from core.runs.tool_effects.arguments import redact_tool_args

    if isinstance(value, dict):
        return redact_tool_args(value)
    return mask_sensitive_data(value, field_patterns=REDACT_FIELDS)


source_var: ContextVar[str] = ContextVar("log_current_source", default="main_agent")


subagent_log_id_var: ContextVar[Optional[str]] = ContextVar(
    "log_current_subagent", default=None
)


current_message_id: ContextVar[str] = ContextVar("log_current_message", default="")


# Shared request correlation survives model gateway token rotation.
model_call_id = ContextVar("desktop_model_call_id", default="")
