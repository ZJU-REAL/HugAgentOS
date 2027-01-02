"""Scan per-user memory inventory for stale entries, near-duplicates, and contradictions."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from core.evolution.assessment.similarity import VectorIndex, embed_texts
from core.evolution.constants import FINDING_CONTRADICTION, FINDING_DUPLICATE, FINDING_STALE
from core.memory.constants import LAYER_FACT
from core.memory.recall.ref_shadow import build_ref_id
from core.memory.recall.types import content_hash
from core.memory.vector.entries import get_all_memories

logger = logging.getLogger(__name__)

_DUPLICATE_THRESHOLD = 0.93
_SAME_SUBJECT_THRESHOLD = 0.72
_STALE_AFTER_DAYS = 90
_MIN_STORE_SIZE = 8

_NEGATION_MARKERS = (
    "不要",
    "不用",
    "别",
    "无需",
    "不再",
    "禁止",
    "取消",
    "改为",
    "不是",
    "并非",
    "never",
    "not ",
    "no longer",
    "instead of",
    "stop ",
)


@dataclass
class MemoryRecord:
    """One memory entry as stored."""

    memory_id: str
    content: str
    content_hash: str
    workspace_id: str = "default"
    memory_type: str = "procedural"
    created_at: Optional[datetime] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def applies_to(self) -> str:
        return str(self.metadata.get("applies_to") or "")

    @property
    def why(self) -> str:
        return str(self.metadata.get("why") or "")


@dataclass
class ScanFinding:
    """One inventory finding (stale, duplicate, or contradiction)."""

    kind: str
    refs: List[str]
    memory_ids: List[str]
    reason: str
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "refs": list(self.refs),
            "memory_ids": list(self.memory_ids),
            "reason": self.reason,
            "detail": dict(self.detail),
        }


def parse_time(value: Any) -> Optional[datetime]:
    if isinstance(value, str) and value:
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def to_records(raw_items: Sequence[Dict[str, Any]]) -> List[MemoryRecord]:
    """Normalise raw store rows into ``MemoryRecord`` items."""

    records: List[MemoryRecord] = []
    for raw in raw_items or []:
        if not isinstance(raw, dict) or not (
            text := str(raw.get("memory") or raw.get("content") or "").strip()
        ):
            continue
        meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        records.append(
            MemoryRecord(
                memory_id=str(raw.get("id") or raw.get("memory_id") or ""),
                content=text,
                content_hash=content_hash(text),
                workspace_id=str(meta.get("workspace_id") or "default"),
                memory_type=str(meta.get("memory_type") or "procedural"),
                created_at=parse_time(raw.get("created_at") or raw.get("updated_at")),
                metadata=meta,
            )
        )
    return records


def _looks_opposed(a: str, b: str) -> bool:
    return any(m in a for m in _NEGATION_MARKERS) != any(m in b for m in _NEGATION_MARKERS)


def scan_records(
    records: Sequence[MemoryRecord],
    *,
    user_id: str,
    retrieved_refs: Optional[Dict[str, int]] = None,
    now: Optional[datetime] = None,
    vectors: Optional[List[List[float]]] = None,
) -> List[ScanFinding]:
    """Scan one subject's memory inventory for stale, duplicate, and contradicting entries."""
    items = list(records)
    if not items:
        return []

    def ref_of(record: MemoryRecord) -> str:
        return build_ref_id(
            layer=LAYER_FACT,
            user_id=user_id,
            workspace_id=record.workspace_id,
            content_hash=record.content_hash,
        )

    findings = _stale(items, ref_of, retrieved_refs or {}, now or datetime.now(timezone.utc))
    if len(items) < _MIN_STORE_SIZE:
        return findings
    if vectors is None:
        vectors = embed_texts([r.content for r in items])
    if vectors is None or len(vectors) != len(items):
        logger.info("[memory-scan] pairwise scan skipped: no embeddings")
        return findings
    return findings + _similar_pairs(items, vectors, ref_of)


def _stale(
    items: Sequence[MemoryRecord],
    ref_of: Callable[[MemoryRecord], str],
    retrieved_refs: Dict[str, int],
    now: datetime,
) -> List[ScanFinding]:
    cutoff = now - timedelta(days=_STALE_AFTER_DAYS)
    findings: List[ScanFinding] = []
    for rec in items:
        if (
            rec.created_at is None
            or rec.created_at > cutoff
            or retrieved_refs.get(ref := ref_of(rec))
        ):
            continue
        findings.append(
            ScanFinding(
                kind=FINDING_STALE,
                refs=[ref],
                memory_ids=[rec.memory_id],
                reason=f"写入已超过 {_STALE_AFTER_DAYS} 天且从未被检索命中——无界增长的记忆库会拉低所有条目的检索精度",
                detail={"age_days": (now - rec.created_at).days, "memory_type": rec.memory_type},
            )
        )
    return findings


def _similar_pairs(
    items: Sequence[MemoryRecord],
    vectors: List[List[float]],
    ref_of: Callable[[MemoryRecord], str],
) -> List[ScanFinding]:
    """Entries of one workspace that say the same thing, or the opposite about one subject."""
    findings: List[ScanFinding] = []
    nearby = VectorIndex(vectors)
    merged: Set[int] = set()
    for i, rec_i in enumerate(items):
        if i in merged:
            continue
        others = [
            j
            for j in range(i + 1, len(items))
            if j not in merged and items[j].workspace_id == rec_i.workspace_id
        ]
        for j, sim in nearby.close(i, others, _SAME_SUBJECT_THRESHOLD):
            rec_j = items[j]
            opposed = _looks_opposed(rec_i.content, rec_j.content)
            if sim >= _DUPLICATE_THRESHOLD and not opposed:
                merged.add(j)
                findings.append(
                    ScanFinding(
                        kind=FINDING_DUPLICATE,
                        refs=[ref_of(rec_i), ref_of(rec_j)],
                        memory_ids=[rec_i.memory_id, rec_j.memory_id],
                        reason=f"两条记忆语义重复（相似度 {sim:.2f}）——重复条目在有界检索预算里会挤掉其它记忆",
                        detail={
                            "similarity": round(sim, 4),
                            "keep": rec_i.content[:160],
                            "supersede": rec_j.content[:160],
                        },
                    )
                )
            elif opposed:
                findings.append(
                    ScanFinding(
                        kind=FINDING_CONTRADICTION,
                        refs=[ref_of(rec_i), ref_of(rec_j)],
                        memory_ids=[rec_i.memory_id, rec_j.memory_id],
                        reason=f"两条记忆指向同一主体但方向相反（相似度 {sim:.2f}）——检索到哪一条会变成抛硬币，且新的那条不自动就是对的",
                        detail={
                            "similarity": round(sim, 4),
                            "a": rec_i.content[:160],
                            "b": rec_j.content[:160],
                            "a_created": rec_i.created_at.isoformat() if rec_i.created_at else "",
                            "b_created": rec_j.created_at.isoformat() if rec_j.created_at else "",
                        },
                    )
                )
    return findings


async def scan_user_memories(
    user_id: str,
    *,
    retrieved_refs: Optional[Dict[str, int]] = None,
    limit: int = 500,
) -> List[ScanFinding]:
    """Load one subject's store and scan it."""

    records = to_records(await get_all_memories(user_id, top_k=limit))
    return scan_records(records, user_id=user_id, retrieved_refs=retrieved_refs)


def procedural_records(records: Sequence[MemoryRecord]) -> List[MemoryRecord]:
    """Filter to procedural entries eligible for skill compilation."""
    return [r for r in records if r.memory_type == "procedural"]
