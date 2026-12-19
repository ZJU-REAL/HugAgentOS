"""Group episodes by user request intent (embeddings with character n-gram fallback)."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.evolution.constants import METHOD_EMBEDDING, METHOD_LEXICAL, METHOD_NONE

logger = logging.getLogger(__name__)

EMBED_THRESHOLD = 0.70
LEXICAL_THRESHOLD = 0.28
MIN_TEXT_LEN = 6

_ALIAS_CACHE: Optional[Dict[str, str]] = None
_PUNCT = re.compile(r"[\s，。？！、；：,.?!;:()（）\[\]【】\"\'`~—\-_/\\|]+")


@dataclass
class IntentCluster:
    """A group of episodes that asked for the same thing."""

    cluster_id: str
    method: str
    episode_ids: List[str] = field(default_factory=list)
    representative: str = ""
    tool_signatures: List[str] = field(default_factory=list)
    success_count: int = 0
    total_count: int = 0
    task_types: List[str] = field(default_factory=list)
    memory_refs: List[str] = field(default_factory=list)
    chat_ids: List[str] = field(default_factory=list)

    @property
    def support(self) -> int:
        return len(self.episode_ids)

    @property
    def occasions(self) -> int:
        return len(self.chat_ids) or len(self.episode_ids)

    @property
    def success_rate(self) -> float:
        return self.success_count / self.total_count if self.total_count else 0.0

    @property
    def plan_variety(self) -> int:
        return len(self.tool_signatures)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cluster_id": self.cluster_id, "method": self.method,
            "support": self.support, "occasions": self.occasions,
            "representative": self.representative[:120],
            "plan_variety": self.plan_variety, "success_rate": round(self.success_rate, 3),
            "episode_ids": self.episode_ids[:20], "task_types": list(self.task_types),
            "memory_refs": self.memory_refs[:40],
        }


def load_entity_aliases() -> Dict[str, str]:
    """Load ``alias -> canonical`` table from active ontology packs (process-cached)."""
    global _ALIAS_CACHE
    if _ALIAS_CACHE is not None:
        return _ALIAS_CACHE
    aliases: Dict[str, str] = {}
    try:
        from core.db.engine import SessionLocal
        from core.db.models import OntologyPack, OntologyPackVersion

        with SessionLocal() as db:
            version_ids = [
                p.active_version_id
                for p in db.query(OntologyPack).filter(OntologyPack.active_version_id.isnot(None)).all()
            ]
            if version_ids:
                for version in db.query(OntologyPackVersion).filter(OntologyPackVersion.version_id.in_(version_ids)).all():
                    content = getattr(version, "content", None) or {}
                    if not isinstance(content, dict):
                        continue
                    for concept in content.get("concepts") or []:
                        if not isinstance(concept, dict) or not (canonical := str(concept.get("name") or "").strip()):
                            continue
                        for alias in concept.get("aliases") or []:
                            if (alias_text := str(alias).strip()) and alias_text != canonical:
                                aliases[alias_text.lower()] = canonical
    except Exception as exc:  # noqa: BLE001
        logger.debug("[similarity] alias table unavailable: %s", exc)
    _ALIAS_CACHE = aliases
    return aliases


def canonicalise(text: str, aliases: Optional[Dict[str, str]] = None) -> str:
    """Rewrite known aliases longest-first to their canonical form."""
    table = load_entity_aliases() if aliases is None else aliases
    if not table:
        return text
    result = text
    for alias in sorted(table, key=len, reverse=True):
        if alias:
            result = re.compile(re.escape(alias), re.IGNORECASE).sub(table[alias], result)
    return result


def _normalise(text: str) -> str:
    return _PUNCT.sub("", str(text or "")).lower()


def ngrams(text: str, n: int = 3) -> set:
    """Character n-grams of normalized text."""
    cleaned = _normalise(text)
    if len(cleaned) < n:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + n] for i in range(len(cleaned) - n + 1)}


def lexical_similarity(a: str, b: str, n: int = 3) -> float:
    """Jaccard overlap of character n-grams."""
    ga, gb = ngrams(a, n), ngrams(b, n)
    if not ga or not gb:
        return 0.0
    union = len(ga | gb)
    return len(ga & gb) / union if union else 0.0


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def _embed_all(texts: Sequence[str]) -> Optional[List[List[float]]]:
    try:
        from core.models.embedding import embed_batch

        vectors = embed_batch(list(texts))
    except Exception as exc:  # noqa: BLE001
        logger.info("[similarity] embedding unavailable, falling back to n-grams: %s", exc)
        return None
    if not vectors or len(vectors) != len(texts) or not all(vectors):
        logger.info("[similarity] embedding returned an incomplete batch; using n-grams")
        return None
    return vectors


def _greedy_cluster(items: List[Tuple[str, str]], similarity, threshold: float) -> List[List[int]]:
    clusters: List[List[int]] = []
    reps: List[int] = []
    for index in range(len(items)):
        for slot, rep in enumerate(reps):
            if similarity(rep, index) >= threshold:
                clusters[slot].append(index)
                break
        else:
            clusters.append([index])
            reps.append(index)
    return clusters


def cluster_intents(
    episodes: Sequence[Dict[str, Any]], *, min_support: int = 2, prefer_embeddings: bool = True,
) -> Tuple[List[IntentCluster], str]:
    """Group episodes by request intent; returns ``(clusters, method)``."""
    usable = [
        ep for ep in episodes
        if len(_normalise(ep.get("objective") or ep.get("objective_preview") or "")) >= MIN_TEXT_LEN
    ]
    if not usable:
        return [], METHOD_NONE
    aliases = load_entity_aliases()
    texts = [canonicalise(str(ep.get("objective") or ep.get("objective_preview") or ""), aliases) for ep in usable]

    vectors = _embed_all(texts) if prefer_embeddings else None
    if vectors is not None:
        method, threshold = METHOD_EMBEDDING, EMBED_THRESHOLD
        similarity = lambda i, j: cosine(vectors[i], vectors[j])  # noqa: E731
    else:
        method, threshold = METHOD_LEXICAL, LEXICAL_THRESHOLD
        similarity = lambda i, j: lexical_similarity(texts[i], texts[j])  # noqa: E731

    clusters: List[IntentCluster] = []
    for slot, members in enumerate(_greedy_cluster([(t, t) for t in texts], similarity, threshold)):
        if len(members) < min_support:
            continue
        signatures, task_types, memory_refs, chat_ids, success = set(), set(), set(), set(), 0
        for index in members:
            ep = usable[index]
            if tools := [str(t) for t in (ep.get("tool_sequence") or [])]:
                signatures.add("→".join(tools))
            if ep.get("verdict") == "success":
                success += 1
            if tt := str(ep.get("task_type") or "").strip():
                task_types.add(tt)
            memory_refs.update(str(r) for r in (ep.get("memory_refs") or []) if r)
            if cid := str(ep.get("chat_id") or "").strip():
                chat_ids.add(cid)
        clusters.append(IntentCluster(
            cluster_id=f"intent-{slot:03d}", method=method,
            episode_ids=[str(usable[i].get("episode_id") or "") for i in members],
            representative=texts[members[0]], tool_signatures=sorted(signatures),
            success_count=success, total_count=len(members),
            task_types=sorted(task_types), memory_refs=sorted(memory_refs), chat_ids=sorted(chat_ids),
        ))
    clusters.sort(key=lambda c: c.support, reverse=True)
    return clusters, method
