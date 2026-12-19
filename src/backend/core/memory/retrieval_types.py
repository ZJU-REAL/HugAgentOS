"""Structured memory-retrieval contract for L1/L2/L3 attribution and text projection."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from core.memory.constants import LAYER_FACT, LAYER_GRAPH

_FACT_HEADER = "## 关于该用户的已知背景信息（来自历史会话记忆）"
_RELATION_HEADER = "\n## 用户相关实体关系"


def content_hash(text: str) -> str:
    """Stable short whitespace-normalized hash of memory content."""
    return hashlib.sha256(" ".join((text or "").split()).encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class RetrievedMemory:
    """One recalled memory item that survived filtering."""

    memory_id: str
    layer: str
    content: str
    content_hash: str
    score: float
    adjusted_score: float
    rank: int
    workspace_id: str = "default"
    confidentiality: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_event_payload(self) -> Dict[str, Any]:
        """Compact trace payload without raw content."""
        return {
            "memory_id": self.memory_id,
            "layer": self.layer,
            "content_hash": self.content_hash,
            "score": round(self.score, 4),
            "adjusted_score": round(self.adjusted_score, 4),
            "rank": self.rank,
            "workspace_id": self.workspace_id,
            "confidentiality": self.confidentiality,
        }


@dataclass(frozen=True)
class RetrievedRelation:
    """One L3 graph-memory relation triple."""

    source: str
    relationship: str
    target: str
    rank: int
    workspace_id: str = "default"
    relation_id: str = ""
    predicate: str = ""
    confidence: float = 0.0

    @property
    def is_complete(self) -> bool:
        return bool(self.source and self.relationship and self.target)

    @property
    def content_hash(self) -> str:
        return content_hash(f"{self.source}|{self.relationship}|{self.target}")

    def to_event_payload(self) -> Dict[str, Any]:
        return {
            "layer": LAYER_GRAPH,
            "relation_id": self.relation_id,
            "predicate": self.predicate,
            "confidence": round(self.confidence, 4),
            "content_hash": self.content_hash,
            "rank": self.rank,
            "workspace_id": self.workspace_id,
        }


@dataclass(frozen=True)
class MemoryRetrievalResult:
    """Outcome of one retrieval attempt, including degraded states."""

    items: Tuple[RetrievedMemory, ...] = ()
    relations: Tuple[RetrievedRelation, ...] = ()
    recalled_count: int = 0
    filtered_count: int = 0
    degraded: bool = False
    degrade_reason: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.items and not self.relations

    def to_text(self) -> str:
        """Render the injectable prompt block."""
        if self.is_empty:
            return ""
        lines = [_FACT_HEADER]
        lines.extend(f"- {text}" for item in self.items if (text := (item.content or "").strip()))
        if self.relations:
            lines.append(_RELATION_HEADER)
            lines.extend(
                f"- {r.source} → {r.relationship} → {r.target}" for r in self.relations[:5] if r.is_complete
            )
        return "\n".join(lines)

    def to_event_payload(self) -> Dict[str, Any]:
        """Summary written into the Episode trace event."""
        return {
            "recalled": self.recalled_count,
            "injected": len(self.items),
            "relations": len(self.relations),
            "degraded": self.degraded,
            "degrade_reason": self.degrade_reason,
            "items": [item.to_event_payload() for item in self.items],
            "graph": [relation.to_event_payload() for relation in self.relations],
        }

    @classmethod
    def degraded_result(cls, reason: str) -> "MemoryRetrievalResult":
        return cls(degraded=True, degrade_reason=reason)


def _float_or(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def build_memory_item(
    raw: Dict[str, Any], *, rank: int, layer: str = LAYER_FACT, default_workspace: str = "default"
) -> Optional[RetrievedMemory]:
    """Convert one raw store record into a typed item, returning None on malformed inputs."""
    if not isinstance(raw, dict):
        return None
    text = raw.get("memory") or ""
    meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    score = _float_or(raw.get("score", 1.0), 0.0)
    adjusted = _float_or(raw.get("_adjusted_score", score), score)
    return RetrievedMemory(
        memory_id=str(raw.get("id") or raw.get("memory_id") or ""),
        layer=layer,
        content=text,
        content_hash=content_hash(text),
        score=score,
        adjusted_score=adjusted,
        rank=rank,
        workspace_id=str(meta.get("workspace_id") or default_workspace),
        confidentiality=str(meta.get("confidentiality") or ""),
        metadata=meta,
    )
