"""Let users review, approve and activate candidates for themselves."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from core.evolution.constants import (
    ACTIVE,
    DRAFT,
    METADATA_KEY,
    OWN_EVIDENCE_THRESHOLD,
    PRIVACY_PRIVATE,
    REPLAY_PASSED,
    TERMINAL_STAGES,
)
from core.evolution.release.activation import materialise_skill_candidate
from core.evolution.release.change_preview import change_preview
from core.evolution.release.memory_ops import apply_memory_candidate
from core.evolution.release.skill_document import SkillChange
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ChatMessage
from core.foundation.db.models.evolution import (
    EvolutionCandidate,
    EvolutionEpisode,
    EvolutionRelease,
)
from sqlalchemy import and_, or_
from sqlalchemy.orm import load_only

logger = logging.getLogger(__name__)

_PAGE = 200
_MEMORY_ACTION_LABELS = {"reweight": "调整这条记忆的权重", "merge": "合并这几条重复记忆"}


def personal_action(candidate) -> Optional[Dict[str, str]]:
    """Return the personal action metadata a user may take on ``candidate``, or ``None``."""
    kind, operation, risk = (
        str(candidate.target_kind or ""),
        str(candidate.operation or ""),
        str(candidate.risk_tier or "medium"),
    )
    if kind == "memory":
        if operation not in _MEMORY_ACTION_LABELS:
            return None
        return {
            "action": "apply_memory",
            "label": _MEMORY_ACTION_LABELS[operation],
            "effect": "只改变检索权重，不会删除记忆，可随时撤销",
        }
    if kind == "skill" and operation in ("new", "patch", "merge"):
        if str(candidate.status or "") not in (REPLAY_PASSED, ACTIVE) and risk != "low":
            return None
        return {
            "action": "install_skill",
            "label": "为我启用",
            "effect": "作为你的私有技能安装，只对你生效",
        }
    return None


def personally_activated_ids(db, user_id: str, candidate_ids: List[str]) -> set:
    """Candidate ids this user already turned into a non-terminal personal release."""
    if not candidate_ids:
        return set()
    out = set()
    try:
        for release in (
            db.query(EvolutionRelease)
            .filter(EvolutionRelease.candidate_id.in_(candidate_ids))
            .all()
        ):
            if (
                str((release.scope_filter or {}).get("owner_user_id") or "") == user_id
                and str(release.stage or "") not in TERMINAL_STAGES
            ):
                out.add(release.candidate_id)
    except Exception as exc:
        logger.warning("[evo-settings] personal release lookup failed: %s", exc)
        db.rollback()
    return out


def _offers(db, user_id: str, candidates: List[Any]) -> List[Dict[str, Any]]:
    """Those of ``candidates`` (id, evidence) the user may approve, as the queue shows them."""

    refs_of = {c.candidate_id: {str(ref) for ref in c.evidence_refs or []} for c in candidates}
    cited = set().union(*refs_of.values())
    own_ids = (
        {
            episode_id
            for (episode_id,) in db.query(EvolutionEpisode.episode_id).filter(
                EvolutionEpisode.user_id == user_id, EvolutionEpisode.episode_id.in_(cited)
            )
        }
        if cited
        else set()
    )
    mostly_own = [
        cid
        for cid, refs in refs_of.items()
        if refs and len(refs & own_ids) / len(refs) >= OWN_EVIDENCE_THRESHOLD
    ]
    if not mostly_own:
        return []
    already_mine = personally_activated_ids(db, user_id, mostly_own)
    full = {
        c.candidate_id: c
        for c in db.query(EvolutionCandidate).filter(
            EvolutionCandidate.candidate_id.in_(mostly_own)
        )
    }
    out: List[Dict[str, Any]] = []
    for candidate_id in mostly_own:
        candidate = full.get(candidate_id)
        if (
            candidate is None
            or candidate_id in already_mine
            or (action := personal_action(candidate)) is None
        ):
            continue
        preview = change_preview(candidate)
        if str(candidate.target_kind or "") == "skill":
            if preview.get("type") == "skill_sequence":
                if len(preview.get("steps") or []) < 2 and not (
                    preview.get("ordering_constraints") or []
                ):
                    continue
            elif preview.get("type") != "skill_document":
                continue
        refs = refs_of[candidate_id]
        mine = refs & own_ids
        out.append(
            {
                "candidate_id": candidate.candidate_id,
                "target_kind": candidate.target_kind,
                "operation": candidate.operation,
                "summary": (candidate.hypothesis or "")[:140],
                "status": candidate.status,
                "risk_tier": candidate.risk_tier,
                "your_episodes": len(mine),
                "total_evidence": len(refs),
                "own_share": round(len(mine) / len(refs), 3),
                "tool_sequence": SkillChange.from_ir(candidate.ir).tools,
                "action": action["action"],
                "action_label": action["label"],
                "action_effect": action["effect"],
                "change": preview,
                "created_at": candidate.created_at.isoformat() if candidate.created_at else None,
            }
        )
    return out


def pending_for_user(
    user_id: str, *, limit: int = 20, candidate_id: str = ""
) -> List[Dict[str, Any]]:
    """Return candidates this user may approve for themselves (or just ``candidate_id``, if they may).

    Reads every open candidate newest first, a page at a time, until ``limit`` are found: other
    people's newer candidates must not push this user's out of reach.
    """
    if not user_id:
        return []
    try:
        with SessionLocal() as db:
            open_candidates = (
                db.query(
                    EvolutionCandidate.candidate_id,
                    EvolutionCandidate.evidence_refs,
                    EvolutionCandidate.created_at,
                )
                .filter(EvolutionCandidate.status.in_((DRAFT, REPLAY_PASSED)))
                .order_by(
                    EvolutionCandidate.created_at.desc(), EvolutionCandidate.candidate_id.desc()
                )
            )
            if candidate_id:
                open_candidates = open_candidates.filter(
                    EvolutionCandidate.candidate_id == candidate_id
                )
            out: List[Dict[str, Any]] = []
            page = open_candidates.limit(_PAGE).all()
            while page:
                out.extend(_offers(db, user_id, page))
                if len(out) >= limit or len(page) < _PAGE:
                    break
                last = page[-1]
                page = (
                    open_candidates.filter(
                        or_(
                            EvolutionCandidate.created_at < last.created_at,
                            and_(
                                EvolutionCandidate.created_at == last.created_at,
                                EvolutionCandidate.candidate_id < last.candidate_id,
                            ),
                        )
                    )
                    .limit(_PAGE)
                    .all()
                )
            return out[:limit]
    except Exception as exc:
        logger.warning("[evo-settings] pending candidates failed: %s", exc)
        return []


def approve_for_user(candidate_id: str, user_id: str) -> Dict[str, Any]:
    """Approve and activate a candidate for ``user_id`` only."""

    row = (
        next(iter(pending_for_user(user_id, limit=1, candidate_id=candidate_id)), None)
        if candidate_id
        else None
    )
    if row is None:
        with SessionLocal() as db:
            if candidate_id in personally_activated_ids(db, user_id, [candidate_id]):
                raise PermissionError("该候选你已启用过，对应能力已在你的技能列表中，无需重复启用")
        raise PermissionError(
            "该候选无法由你单独批准：可能主要来自他人的对话证据，或属于影响全体成员的编排/退役变更，需管理员审批"
        )

    if row["action"] == "apply_memory":
        result = apply_memory_candidate(
            candidate_id, approver=f"user:{user_id}", require_user_id=user_id
        )
    else:
        result = materialise_skill_candidate(
            candidate_id, approver=f"user:{user_id}", force=True, owner_user_id=user_id
        )
    result["scope"] = "personal"
    return result


def summarise_contributions(user_id: str) -> Dict[str, Any]:
    """Summarise episodes, memory writes, and candidates linked to ``user_id``."""
    empty = {
        "episodes": 0,
        "contributed_episodes": 0,
        "private_episodes": 0,
        "candidates": [],
        "memory_written": 0,
    }
    if not user_id:
        return empty
    try:
        with SessionLocal() as db:
            episodes = (
                db.query(
                    EvolutionEpisode.episode_id,
                    EvolutionEpisode.message_id,
                    EvolutionEpisode.privacy_class,
                )
                .filter(EvolutionEpisode.user_id == user_id)
                .order_by(EvolutionEpisode.created_at.desc())
                .limit(500)
                .all()
            )
            if not episodes:
                return empty
            episode_ids = {e.episode_id for e in episodes}
            contributed = sum(1 for e in episodes if e.privacy_class != PRIVACY_PRIVATE)
            # What each turn's settlement says it wrote; retrieval counts are what it read.
            memory_written = sum(
                gain or 0
                for (gain,) in db.query(
                    ChatMessage.extra_data[(METADATA_KEY, "gain")].as_integer()
                ).filter(ChatMessage.message_id.in_([e.message_id for e in episodes]))
            )
            candidates = []
            for cand in (
                db.query(EvolutionCandidate)
                .options(
                    load_only(
                        EvolutionCandidate.target_kind,
                        EvolutionCandidate.hypothesis,
                        EvolutionCandidate.status,
                        EvolutionCandidate.risk_tier,
                        EvolutionCandidate.evidence_refs,
                        EvolutionCandidate.created_at,
                    )
                )
                .order_by(EvolutionCandidate.created_at.desc())
                .limit(200)
            ):
                refs = set(cand.evidence_refs or [])
                if not (shared := refs & episode_ids):
                    continue
                candidates.append(
                    {
                        "candidate_id": cand.candidate_id,
                        "target_kind": cand.target_kind,
                        "summary": (cand.hypothesis or "")[:120],
                        "status": cand.status,
                        "risk_tier": cand.risk_tier,
                        "your_episodes": len(shared),
                        "total_evidence": len(refs),
                        "created_at": cand.created_at.isoformat() if cand.created_at else None,
                    }
                )
            return {
                "episodes": len(episodes),
                "contributed_episodes": contributed,
                "private_episodes": len(episodes) - contributed,
                "candidates": candidates,
                "memory_written": memory_written,
            }
    except Exception as exc:
        logger.warning("[evo-settings] contribution summary failed: %s", exc)
        return empty
