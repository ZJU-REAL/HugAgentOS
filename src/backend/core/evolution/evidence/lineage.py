"""证据与血缘账本：pack / 归因决策 / 晋升链的持久化。

* **幂等**：所有 id 由内容派生，重复写入落在同一行，重复运行 cycle 不会让账本膨胀。
* **尽力而为**：写入失败只降级为日志，绝不让候选生成或激活失败。
* **不可变**：pack 与决策一经写入不再更新；血缘边只增不改。
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.evolution.evidence.evidence_contract import CapabilityEvidencePackV2
from core.evolution.constants import (
    REL_ASSEMBLED_INTO,
    REL_COMPILED_FROM,
    REL_CONSTRAINED_BY,
    REL_PERSONALIZED_BY,
    REL_ROLLED_BACK_TO,
    REL_VALIDATED_BY,
)

logger = logging.getLogger(__name__)

LINK_RELATIONS = frozenset(
    {
        REL_COMPILED_FROM,
        REL_CONSTRAINED_BY,
        REL_VALIDATED_BY,
        REL_ASSEMBLED_INTO,
        REL_ROLLED_BACK_TO,
        REL_PERSONALIZED_BY,
    }
)


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def persist_evidence_pack(pack: CapabilityEvidencePackV2) -> str:
    """Store an immutable pack, one row per content; returns its ``pack_id``."""
    pack_id = pack.pack_id
    try:
        from core.db.engine import SessionLocal
        from core.db.models.evolution import EvolutionEvidencePack

        with SessionLocal() as db:
            if db.get(EvolutionEvidencePack, pack_id) is None:
                db.add(
                    EvolutionEvidencePack(
                        pack_id=pack_id,
                        schema_version=pack.schema_version,
                        pack_hash=pack.content_hash(),
                        scope=pack.candidate_scope,
                        pack=pack.to_dict(),
                        support=pack.support,
                    )
                )
                db.commit()
    except Exception as exc:  # noqa: BLE001 - the ledger must never fail the flow
        logger.debug("[lineage] evidence pack persist skipped: %s", exc)
    return pack_id


def load_evidence_pack(pack_id: str) -> Optional[CapabilityEvidencePackV2]:
    if not pack_id:
        return None
    try:
        from core.db.engine import SessionLocal
        from core.db.models.evolution import EvolutionEvidencePack

        with SessionLocal() as db:
            row = db.get(EvolutionEvidencePack, pack_id)
            if row is None:
                return None
            return CapabilityEvidencePackV2.from_dict(row.pack or {})
    except Exception as exc:  # noqa: BLE001
        logger.debug("[lineage] evidence pack load failed: %s", exc)
        return None


def record_credit_decision(credit: Dict[str, Any], *, episode_id: str = "") -> str:
    """Persist one attribution verdict; returns its stable ``decision_id``.

    The id is content-derived, so the same verdict recorded twice is one row.
    """
    canonical = json.dumps(
        {
            "selected": credit.get("selected"),
            "verdict": credit.get("verdict"),
            "scores": credit.get("scores"),
            "features": credit.get("features"),
            "assigner_version": credit.get("assigner_version"),
            "episode_id": episode_id,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    decision_id = "cred_" + _digest(canonical)[:24]
    try:
        from core.db.engine import SessionLocal
        from core.db.models.evolution import EvolutionCreditDecision

        with SessionLocal() as db:
            if db.get(EvolutionCreditDecision, decision_id) is None:
                db.add(
                    EvolutionCreditDecision(
                        decision_id=decision_id,
                        episode_id=episode_id or None,
                        selected=str(credit.get("selected") or "no_update"),
                        verdict=str(credit.get("verdict") or ""),
                        confidence=float(credit.get("confidence") or 0.0),
                        scores=credit.get("scores") or {},
                        features=credit.get("features") or {},
                        explanation=str(credit.get("explanation") or "")[:2000],
                        assigner_version=str(credit.get("assigner_version") or ""),
                    )
                )
                db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[lineage] credit decision persist skipped: %s", exc)
    return decision_id


def record_links(
    edges: Sequence[Tuple[str, str, str, str, str]],
    *,
    candidate_id: str = "",
) -> List[str]:
    """Write lineage edges ``(source_kind, source_id, relation, target_kind, target_id)``.

    Idempotent per edge; unknown relations are refused loudly rather than
    stored, because a lineage graph with free-text edge labels answers nothing.
    """
    written: List[str] = []
    try:
        from core.db.engine import SessionLocal
        from core.db.models.evolution import EvolutionPromotionLink

        with SessionLocal() as db:
            for source_kind, source_id, relation, target_kind, target_id in edges:
                if relation not in LINK_RELATIONS:
                    logger.warning("[lineage] unknown link relation refused: %s", relation)
                    continue
                if not source_id or not target_id:
                    continue
                link_id = "plink_" + _digest(
                    source_kind, source_id, relation, target_kind, target_id
                )[:24]
                if db.get(EvolutionPromotionLink, link_id) is None:
                    db.add(
                        EvolutionPromotionLink(
                            link_id=link_id,
                            source_kind=source_kind,
                            source_id=source_id,
                            relation=relation,
                            target_kind=target_kind,
                            target_id=target_id,
                            candidate_id=candidate_id or None,
                        )
                    )
                written.append(link_id)
            db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[lineage] link persist skipped: %s", exc)
        return []
    return written


def links_for_skill(
    pack: CapabilityEvidencePackV2, *, skill_id: str, skill_version: str
) -> List[Tuple[str, str, str, str, str]]:
    """The full lineage a materialised skill owes its evidence pack."""
    target = f"{skill_id}@{skill_version}" if skill_version else skill_id
    edges: List[Tuple[str, str, str, str, str]] = []
    for procedure in pack.procedures:
        ref = procedure.get("ref") or {}
        source_id = str(ref.get("external_id") or ref.get("content_hash") or "")
        if source_id:
            edges.append(("memory", source_id, REL_COMPILED_FROM, "skill", target))
    for relation in pack.graph_context:
        relation_id = str(relation.get("relation_id") or "")
        if relation_id:
            edges.append(("graph_relation", relation_id, REL_CONSTRAINED_BY, "skill", target))
    for episode in pack.episodes:
        episode_id = str(episode.get("episode_id") or "")
        if episode_id:
            edges.append(("episode", episode_id, REL_VALIDATED_BY, "skill", target))
    for policy in pack.profile_policy_refs:
        policy_id = str(policy.get("policy") or "")
        if policy_id:
            edges.append(("profile_policy", policy_id, REL_PERSONALIZED_BY, "skill", target))
    return edges
