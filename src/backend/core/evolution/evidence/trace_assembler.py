"""Assemble scattered turn logs into one idempotent Episode row."""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from datetime import datetime
from typing import Any, Dict, Optional, Sequence

from core.evolution.constants import EV_SKILL_OPENED, EV_TOOL_CALLED, PRIVACY_PRIVATE
from core.evolution.contract import AssetBundle
from core.evolution.evidence.events import TraceEvent, TraceSink, event_rows, split_stored
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ChatMessage, SkillCallLog, SubAgentCallLog, ToolCallLog
from core.foundation.db.models.evolution import EvolutionEpisode, EvolutionTraceEvent
from core.foundation.infra.time import utc_now
from core.memory.sanitizer import sanitized_preview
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


def emit_tool_events(sink: TraceSink, rows: Optional[Sequence[Any]] = None) -> int:
    """Bridge already-recorded tool calls and skill-open signals into the trace stream.

    ``rows`` are the calls when the caller has already read them (:func:`tool_rows_for`).
    """
    if not sink.message_id:
        return 0
    try:
        if rows is None:
            with SessionLocal() as db:
                rows = tool_rows_for(db, sink.message_id, sink.chat_id)
        opened: Dict[str, int] = {}
        for position, row in enumerate(rows):
            if not row.tool_name:
                continue
            sink.append(
                EV_TOOL_CALLED,
                {
                    "tool_name": row.tool_name,
                    "status": row.status,
                    "duration_ms": row.duration_ms,
                    "tool_call_id": row.tool_call_id or "",
                },
                actor_type="tool",
                actor_id=row.tool_name,
            )
            if sid := _opened_skill_id(row):
                opened.setdefault(sid, position)
        for sid, position in opened.items():
            following = [
                str(row.tool_name)
                for row in rows[position + 1 :]
                if row.tool_name and str(row.tool_name) not in _FILE_READING_TOOLS
            ]
            sink.append(
                EV_SKILL_OPENED,
                {"skill_id": sid, "position": position, "tools_after_open": following[:30]},
                asset_kind="skill",
                actor_id=sid,
            )
        return len(rows)
    except Exception as exc:
        logger.debug("[assembler] tool event bridging skipped: %s", exc)
        return 0


def assemble_episode(
    sink: TraceSink,
    *,
    objective: str = "",
    bundle: Optional[AssetBundle] = None,
    outcome: Optional[Dict[str, Any]] = None,
    completed_at: Optional[datetime] = None,
    privacy_class: str = PRIVACY_PRIVATE,
    backfilled: bool = False,
) -> Optional[str]:
    """Store the run ``sink`` observed as one Episode with its events; returns the existing Episode
    when the run already has one. Never raises.

    It stays out of cross-user mining unless the caller says its user agreed.
    """
    message_id = sink.message_id
    if not message_id:
        return None
    outcome = outcome or {}
    try:
        with SessionLocal() as db:
            existing = (
                db.query(EvolutionEpisode.episode_id)
                .filter(EvolutionEpisode.message_id == message_id)
                .scalar()
            )
            if existing is not None:
                sink.flush()
                return existing
            stored, new_events = split_stored(db, message_id, sink.events)
            episode = EvolutionEpisode(
                episode_id=f"ep_{uuid.uuid4().hex[:20]}",
                run_id=sink.run_id or None,
                message_id=message_id,
                chat_id=sink.chat_id or None,
                user_id=sink.user_id or None,
                tenant_id="default",
                task_type="chat",
                objective_hash=_objective_hash(objective),
                objective_preview=sanitized_preview(objective, max_chars=_PREVIEW_MAX),
                asset_bundle_id=bundle.bundle_id if bundle is not None else None,
                asset_bundle=bundle.to_dict() if bundle is not None else None,
                bundle_partial=bool(bundle.partial) if bundle is not None else True,
                backfilled=backfilled,
                outcome={**outcome, "log_counts": _count_existing_logs(db, message_id)},
                quality_score=outcome.get("quality_score"),
                cost_usd=outcome.get("cost_usd"),
                risk_result=outcome.get("risk_result"),
                privacy_class=privacy_class,
                event_count=stored + len(new_events),
                completed_at=completed_at or utc_now(),
            )
            db.add(episode)
            db.flush()
            episode_id = episode.episode_id
            if not _attach_events(db, episode_id, message_id, new_events, claim_stored=stored > 0):
                episode.event_count = stored
            event_count = episode.event_count
            db.commit()
    except Exception as exc:
        logger.warning("[assembler] episode assembly failed for %s: %s", message_id, exc)
        sink.flush()  # the observations are worth keeping without it
        return None
    logger.info(
        "[assembler] episode %s assembled (run=%s events=%d)", episode_id, sink.run_id, event_count
    )
    return episode_id


def _attach_events(
    db, episode_id: str, message_id: str, new_events: Sequence[TraceEvent], *, claim_stored: bool
) -> bool:
    """Write the run's events with their episode, in its transaction. A failure keeps the episode
    and loses only the events."""
    try:
        with db.begin_nested():
            db.add_all(event_rows(new_events, episode_id=episode_id))
            if claim_stored:
                db.query(EvolutionTraceEvent).filter(
                    EvolutionTraceEvent.message_id == message_id,
                    EvolutionTraceEvent.episode_id.is_(None),
                ).update({EvolutionTraceEvent.episode_id: episode_id}, synchronize_session=False)
        return True
    except Exception as exc:
        logger.warning("[assembler] events of episode %s not stored: %s", episode_id, exc)
        return False
