"""Assemble scattered turn logs into one idempotent Episode row."""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Sequence

from core.db.engine import SessionLocal
from core.db.models.evolution import EvolutionEpisode, EvolutionTraceEvent
from core.evolution.constants import PRIVACY_PRIVATE
from core.evolution.contract import AssetBundle
from core.evolution.evidence.trace_store import attach_episode
from core.memory.preview import sanitized_preview
from sqlalchemy import case, func, select

logger = logging.getLogger(__name__)

_PREVIEW_MAX = 400
_SKILL_DOC_PATH = re.compile(r"(?:^|/)skills/([A-Za-z0-9_-]+)/(?:SKILL\.md|.+)$")
_FILE_READING_TOOLS = ("view_text_file", "read_file", "read")


def _objective_hash(text: str) -> str:
    return hashlib.sha256(" ".join((text or "").split()).lower().encode("utf-8")).hexdigest()[:32]


def _count_existing_logs(db, message_id: str) -> Dict[str, int]:
    counts = {"tool_calls": 0, "skill_calls": 0, "subagent_calls": 0, "ontology_events": 0}
    try:
        from core.db.models import SkillCallLog, SubAgentCallLog, ToolCallLog

        logs = (("tool_calls", ToolCallLog), ("skill_calls", SkillCallLog), ("subagent_calls", SubAgentCallLog))
        counts.update(db.query(*(
            select(func.count()).select_from(model).where(model.message_id == message_id).scalar_subquery().label(key)
            for key, model in logs
        )).one()._mapping)
    except Exception as exc:
        logger.debug("[assembler] log counting degraded: %s", exc)
    return counts


def tool_rows_for(db, message_id: str, chat_id: str = ""):
    """The run's tool calls in order, without their results (which can be megabytes per turn)."""
    from core.db.models import ChatMessage, ToolCallLog

    # Only the path of a file-reading call is ever looked at.
    args = case((ToolCallLog.tool_name.in_(_FILE_READING_TOOLS), ToolCallLog.tool_args)).label("tool_args")
    calls = db.query(
        ToolCallLog.tool_name, ToolCallLog.status, ToolCallLog.duration_ms, ToolCallLog.tool_call_id, args,
    ).order_by(ToolCallLog.created_at.asc())
    rows = calls.filter(ToolCallLog.message_id == message_id).all()
    if rows or not chat_id:
        return rows
    if db.query(ChatMessage).filter(ChatMessage.chat_id == chat_id, ChatMessage.role == "assistant").count() != 1:
        return []
    return calls.filter(ToolCallLog.chat_id == chat_id).all()


def skill_id_from_path(file_path: str) -> str:
    """Recover the skill id from a skill document file path, or ``""``."""
    normalized = str(file_path or "").replace("\\", "/")
    if match := _SKILL_DOC_PATH.search(normalized):
        return match.group(1)
    parts = [p for p in normalized.split("/") if p]
    return parts[-2] if len(parts) >= 2 and parts[-1].upper() == "SKILL.MD" else ""


def _opened_skill_id(row) -> str:
    if str(row.tool_name or "") not in _FILE_READING_TOOLS:
        return ""
    args = row.tool_args if isinstance(row.tool_args, dict) else {}
    for key in ("file_path", "path", "filepath", "file"):
        if (val := args.get(key)) and (sid := skill_id_from_path(str(val))):
            return sid
    return ""


def emit_tool_events(sink, message_id: str, chat_id: str = "", *, rows: Optional[Sequence[Any]] = None) -> int:
    """Bridge already-recorded tool calls and skill-open signals into the trace stream.

    ``rows`` are the calls when the caller has already read them (:func:`tool_rows_for`).
    """
    if not message_id:
        return 0
    try:
        from core.evolution.constants import EV_SKILL_OPENED, EV_TOOL_CALLED

        if rows is None:
            with SessionLocal() as db:
                rows = tool_rows_for(db, message_id, chat_id)
        opened: Dict[str, int] = {}
        for position, row in enumerate(rows):
            if not row.tool_name:
                continue
            sink.append(
                EV_TOOL_CALLED,
                {"tool_name": row.tool_name, "status": row.status, "duration_ms": row.duration_ms, "tool_call_id": row.tool_call_id or ""},
                actor_type="tool", actor_id=row.tool_name,
            )
            if (sid := _opened_skill_id(row)) and sid not in opened:
                opened[sid] = position
        for sid, position in opened.items():
            following = [str(r.tool_name) for r in rows[position + 1 :] if r.tool_name and str(r.tool_name) not in _FILE_READING_TOOLS]
            sink.append(EV_SKILL_OPENED, {"skill_id": sid, "position": position, "tools_after_open": following[:30]}, asset_kind="skill", actor_id=sid)
        return len(rows)
    except Exception as exc:
        logger.debug("[assembler] tool event bridging skipped: %s", exc)
        return 0


def assemble_episode(
    *,
    message_id: str,
    run_id: str = "",
    chat_id: str = "",
    user_id: str = "",
    tenant_id: str = "default",
    objective: str = "",
    task_type: str = "chat",
    bundle: Optional[AssetBundle] = None,
    outcome: Optional[Dict[str, Any]] = None,
    started_at: Optional[datetime] = None,
    completed_at: Optional[datetime] = None,
    latency_ms: Optional[int] = None,
    privacy_class: str = PRIVACY_PRIVATE,
    backfilled: bool = False,
) -> Optional[str]:
    """Build or return the existing Episode for a run; never raises.

    It stays out of cross-user mining unless the caller says its user agreed.
    """
    if not message_id:
        return None
    try:
        with SessionLocal() as db:
            if (existing := db.query(EvolutionEpisode).filter(EvolutionEpisode.message_id == message_id).first()) is not None:
                return existing.episode_id
            counts = _count_existing_logs(db, message_id)
            event_count = db.query(EvolutionTraceEvent).filter(EvolutionTraceEvent.message_id == message_id).count()
            episode_id = f"ep_{uuid.uuid4().hex[:20]}"
            db.add(EvolutionEpisode(
                episode_id=episode_id, run_id=run_id or None, message_id=message_id,
                chat_id=chat_id or None, user_id=user_id or None, tenant_id=tenant_id or "default",
                task_type=task_type or "chat", objective_hash=_objective_hash(objective),
                objective_preview=sanitized_preview(objective, max_chars=_PREVIEW_MAX),
                asset_bundle_id=bundle.bundle_id if bundle is not None else None,
                asset_bundle=bundle.to_dict() if bundle is not None else None,
                bundle_partial=bool(bundle.partial) if bundle is not None else True,
                backfilled=backfilled, outcome={**(outcome or {}), "log_counts": counts},
                quality_score=(outcome or {}).get("quality_score"), cost_usd=(outcome or {}).get("cost_usd"),
                latency_ms=latency_ms, risk_result=(outcome or {}).get("risk_result"),
                privacy_class=privacy_class, event_count=event_count,
                started_at=started_at, completed_at=completed_at or datetime.now(timezone.utc),
            ))
            db.commit()
    except Exception as exc:
        logger.warning("[assembler] episode assembly failed for %s: %s", message_id, exc)
        return None
    attach_episode(message_id, episode_id)
    logger.info("[assembler] episode %s assembled (run=%s events=%d)", episode_id, run_id, event_count)
    return episode_id
