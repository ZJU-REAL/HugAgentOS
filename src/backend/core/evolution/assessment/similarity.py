"""Group episodes by user request intent (embeddings with character n-gram fallback)."""

from __future__ import annotations

import logging
import math
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from core.evolution.constants import METHOD_EMBEDDING, METHOD_LEXICAL, METHOD_NONE
from core.evolution.edition import active_ontology_contents
from core.models.retrieval import embedding

logger = logging.getLogger(__name__)

EMBED_THRESHOLD = 0.70
LEXICAL_THRESHOLD = 0.28
MIN_TEXT_LEN = 6

_PUNCT = re.compile(r"[\s，。？！、；：,.?!;:()（）\[\]【】\"\'`~—\-_/\\|]+")


@dataclass
class _Shared:
    """What the cycle that is running has already read, if one is (:func:`shared_embeddings`)."""

    vectors: Dict[str, List[float]] = field(default_factory=dict)
    aliases: Optional[Dict[str, str]] = None


_SHARED: ContextVar[Optional[_Shared]] = ContextVar("_SHARED", default=None)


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
    """The ``alias -> canonical`` table of the ontology packs in force; read once per cycle."""
    shared = _SHARED.get() or _Shared()
    if shared.aliases is not None:
        return shared.aliases
    aliases: Dict[str, str] = {}
    try:
        contents = active_ontology_contents()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[similarity] alias table unavailable: %s", exc)
        contents = []
    for concept in (concept for content in contents for concept in content.get("concepts") or []):
        if not isinstance(concept, dict):
            continue
        canonical = str(concept.get("name") or "").strip()
        if not canonical:
            continue
        for alias in concept.get("aliases") or []:
            if (text := str(alias).strip()) and text != canonical:
                aliases[text.lower()] = canonical
    shared.aliases = aliases
    return aliases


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


@contextmanager
def shared_embeddings() -> Iterator[None]:
    """Within the block every text is embedded once, however many engines ask for it."""
    token = _SHARED.set(_Shared())
    try:
        yield
    finally:
        _SHARED.reset(token)


def embed_texts(texts: Sequence[str]) -> Optional[List[List[float]]]:
    """A vector per text, or None when the embedding service cannot give all of them."""
    vectors = (_SHARED.get() or _Shared()).vectors
    missing = [text for text in dict.fromkeys(texts) if text not in vectors]
    if missing:
        try:
            fresh = embedding.embed_batch(missing)
        except Exception as exc:  # noqa: BLE001
            logger.info("[similarity] embedding unavailable: %s", exc)
            return None
        if not fresh or len(fresh) != len(missing) or not all(fresh):
            logger.info("[similarity] embedding returned an incomplete batch")
            return None
        vectors.update(zip(missing, fresh))
    return [vectors[text] for text in texts]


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
    episodes: Sequence[Dict[str, Any]], *, min_support: int = 2,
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

    vectors = embed_texts(texts)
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
