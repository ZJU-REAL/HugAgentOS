"""Scan per-user memory inventory for stale entries, near-duplicates, and contradictions."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.evolution.assessment.similarity import cosine
from core.evolution.constants import FINDING_CONTRADICTION, FINDING_DUPLICATE, FINDING_STALE

logger = logging.getLogger(__name__)

DUPLICATE_THRESHOLD = 0.93
SAME_SUBJECT_THRESHOLD = 0.72
STALE_AFTER_DAYS = 90
MIN_STORE_SIZE = 8

_NEGATION_MARKERS = (
    "不要", "不用", "别", "无需", "不再", "禁止", "取消", "改为", "不是", "并非",
    "never", "not ", "no longer", "instead of", "stop ",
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
            "kind": self.kind, "refs": list(self.refs), "memory_ids": list(self.memory_ids),
            "reason": self.reason, "detail": dict(self.detail),
        }


def _parse_time(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def to_records(raw_items: Sequence[Dict[str, Any]]) -> List[MemoryRecord]:
    """Normalise raw store rows into ``MemoryRecord`` items."""
    from core.memory.retrieval_types import content_hash

    records: List[MemoryRecord] = []
    for raw in raw_items or []:
        if not isinstance(raw, dict) or not (text := str(raw.get("memory") or raw.get("content") or "").strip()):
            continue
        meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        records.append(MemoryRecord(
            memory_id=str(raw.get("id") or raw.get("memory_id") or ""),
            content=text, content_hash=content_hash(text),
            workspace_id=str(meta.get("workspace_id") or "default"),
            memory_type=str(meta.get("memory_type") or "procedural"),
            created_at=_parse_time(raw.get("created_at") or raw.get("updated_at")),
            metadata=meta,
        ))
    return records


def _embed(texts: List[str]) -> Optional[List[List[float]]]:
    try:
        from core.models.embedding import embed_batch

        vectors = embed_batch(texts)
    except Exception as exc:  # noqa: BLE001
        logger.info("[memory-scan] embeddings unavailable: %s", exc)
        return None
    return vectors if (vectors and len(vectors) == len(texts) and all(vectors)) else None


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
    from core.memory.constants import LAYER_FACT
    from core.memory.ref_shadow import build_ref_id

    items = list(records)
    if not items:
        return []
    now, retrieved_refs = now or datetime.now(timezone.utc), retrieved_refs or {}
    ref_of = lambda r: build_ref_id(layer=LAYER_FACT, user_id=user_id, workspace_id=r.workspace_id, content_hash=r.content_hash)  # noqa: E731

    cutoff = now - timedelta(days=STALE_AFTER_DAYS)
    findings: List[ScanFinding] = []
    for rec in items:
        if rec.created_at is None or rec.created_at > cutoff or retrieved_refs.get(ref := ref_of(rec)):
            continue
        findings.append(ScanFinding(
            kind=FINDING_STALE, refs=[ref], memory_ids=[rec.memory_id],
            reason=f"写入已超过 {STALE_AFTER_DAYS} 天且从未被检索命中——无界增长的记忆库会拉低所有条目的检索精度",
            detail={"age_days": (now - rec.created_at).days, "memory_type": rec.memory_type},
        ))

    if len(items) < MIN_STORE_SIZE:
        return findings
    if vectors is None:
        vectors = _embed([r.content for r in items])
    if vectors is None or len(vectors) != len(items):
        logger.info("[memory-scan] pairwise scan skipped: no embeddings")
        return findings

    merged_into: Dict[int, int] = {}
    for i, rec_i in enumerate(items):
        if i in merged_into:
            continue
        for j in range(i + 1, len(items)):
            rec_j = items[j]
            if j in merged_into or rec_i.workspace_id != rec_j.workspace_id:
                continue
            sim = cosine(vectors[i], vectors[j])
            if sim < SAME_SUBJECT_THRESHOLD:
                continue
            opposed = _looks_opposed(rec_i.content, rec_j.content)
            if sim >= DUPLICATE_THRESHOLD and not opposed:
                merged_into[j] = i
                findings.append(ScanFinding(
                    kind=FINDING_DUPLICATE, refs=[ref_of(rec_i), ref_of(rec_j)],
                    memory_ids=[rec_i.memory_id, rec_j.memory_id],
                    reason=f"两条记忆语义重复（相似度 {sim:.2f}）——重复条目在有界检索预算里会挤掉其它记忆",
                    detail={"similarity": round(sim, 4), "keep": rec_i.content[:160], "supersede": rec_j.content[:160]},
                ))
            elif opposed:
                findings.append(ScanFinding(
                    kind=FINDING_CONTRADICTION, refs=[ref_of(rec_i), ref_of(rec_j)],
                    memory_ids=[rec_i.memory_id, rec_j.memory_id],
                    reason=f"两条记忆指向同一主体但方向相反（相似度 {sim:.2f}）——检索到哪一条会变成抛硬币，且新的那条不自动就是对的",
                    detail={
                        "similarity": round(sim, 4), "a": rec_i.content[:160], "b": rec_j.content[:160],
                        "a_created": rec_i.created_at.isoformat() if rec_i.created_at else "",
                        "b_created": rec_j.created_at.isoformat() if rec_j.created_at else "",
                    },
                ))
    return findings


async def scan_user_memories(
    user_id: str,
    *,
    workspace_id: Optional[str] = None,
    retrieved_refs: Optional[Dict[str, int]] = None,
    limit: int = 500,
) -> Tuple[List[MemoryRecord], List[ScanFinding]]:
    """Load one subject's store and scan it."""
    from core.memory.service import get_all_memories

    records = to_records(await get_all_memories(user_id, workspace_id=workspace_id, top_k=limit))
    return records, scan_records(records, user_id=user_id, retrieved_refs=retrieved_refs)


def procedural_records(records: Sequence[MemoryRecord]) -> List[MemoryRecord]:
    """Filter to procedural entries eligible for skill compilation."""
    return [r for r in records if r.memory_type == "procedural"]
