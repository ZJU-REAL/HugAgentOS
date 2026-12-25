"""Group episodes by user request intent (embeddings with character n-gram fallback)."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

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
    return _rewrite(text, _alias_patterns(table))


def _alias_patterns(table: Dict[str, str]) -> List[Tuple[re.Pattern, str]]:
    return [
        (re.compile(re.escape(alias), re.IGNORECASE), table[alias])
        for alias in sorted(table, key=len, reverse=True) if alias
    ]


def _rewrite(text: str, patterns: Sequence[Tuple[re.Pattern, str]]) -> str:
    for pattern, canonical in patterns:
        text = pattern.sub(canonical, text)
    return text


def _normalise(text: str) -> str:
    return _PUNCT.sub("", str(text or "")).lower()


def ngrams(text: str, n: int = 3) -> set:
    """Character n-grams of normalized text."""
    cleaned = _normalise(text)
    if len(cleaned) < n:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + n] for i in range(len(cleaned) - n + 1)}


def lexical_similarity(a: str, b: str) -> float:
    """Jaccard overlap of character n-grams."""
    return _jaccard(ngrams(a), ngrams(b))


def _jaccard(ga: set, gb: set) -> float:
    if not ga or not gb:
        return 0.0
    shared = len(ga & gb)
    return shared / (len(ga) + len(gb) - shared)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


class VectorIndex:
    """Finds the vectors close to one another without a Python ``cosine`` per pair.

    A matrix product narrows the pairs down; :func:`cosine` still decides each remaining one, so the
    result is the same as comparing every pair.
    """

    # Far above the rounding difference between the two computations.
    _SLACK = 1e-6

    def __init__(self, vectors: Sequence[Sequence[float]]) -> None:
        import numpy as np

        self._vectors = vectors
        self._units = None
        if len({len(v) for v in vectors}) == 1:
            matrix = np.asarray(vectors, dtype=np.float64)
            norms = np.linalg.norm(matrix, axis=1, keepdims=True)
            self._units = np.divide(matrix, norms, out=np.zeros_like(matrix), where=norms > 0)

    def close(self, index: int, others: Sequence[int], threshold: float) -> Iterator[Tuple[int, float]]:
        """``(other, similarity)`` of the ``others`` at ``threshold`` (> 0) or above, in their order."""
        if self._units is not None and len(others):
            near = self._units[others] @ self._units[index] >= threshold - self._SLACK
            others = [other for other, keep in zip(others, near) if keep]
        for other in others:
            if (similarity := cosine(self._vectors[other], self._vectors[index])) >= threshold:
                yield other, similarity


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


def _greedy_cluster(count: int, first_match: Callable[[List[int], int], Optional[int]]) -> List[List[int]]:
    """Each item joins the first cluster whose first member ``first_match`` accepts, or starts one."""
    clusters: Dict[int, List[int]] = {}
    reps: List[int] = []
    for index in range(count):
        rep = first_match(reps, index)
        if rep is None:
            clusters[index] = [index]
            reps.append(index)
        else:
            clusters[rep].append(index)
    return list(clusters.values())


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
    patterns = _alias_patterns(aliases)
    texts = [_rewrite(str(ep.get("objective") or ep.get("objective_preview") or ""), patterns) for ep in usable]

    vectors = _embed_all(texts) if prefer_embeddings else None
    if vectors is not None:
        method, nearby = METHOD_EMBEDDING, VectorIndex(vectors)

        def first_match(reps: List[int], index: int) -> Optional[int]:
            return next((rep for rep, _ in nearby.close(index, reps, EMBED_THRESHOLD)), None)
    else:
        method, grams = METHOD_LEXICAL, [ngrams(text) for text in texts]

        def first_match(reps: List[int], index: int) -> Optional[int]:
            return next((rep for rep in reps if _jaccard(grams[rep], grams[index]) >= LEXICAL_THRESHOLD), None)

    clusters: List[IntentCluster] = []
    for slot, members in enumerate(_greedy_cluster(len(texts), first_match)):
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
