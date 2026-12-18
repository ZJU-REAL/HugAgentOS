"""Constants shared by more than one module of the memory package.

Owner module for every memory constant read outside the file that uses it,
including the ones the evolution package reads. Several values are persisted
(vector collection, weight-ledger rows, outbox effect rows, shadow refs), so a
name may move but a value must not change.

Imports only the standard library and other ``constants`` modules.
"""

from __future__ import annotations

from typing import Dict

# ── Vocabularies ─────────────────────────────────────────────────────────────

# Retrieval layers of a memory hit. ``LAYER_GRAPH`` is also the graph layer of
# the evolution evidence pack. Not the ``L1/L2/L3`` turn-card layers, which live
# in extractors/writers.
LAYER_FACT = "fact"  # retrieval_types, weights, evolution episode_views / memory_candidates / memory_scan
LAYER_GRAPH = "graph"  # retrieval_types, ref_shadow (persisted layer), evolution episode_views / evidence_resolver

# Weight-ledger operations and statuses (``evolution_memory_ops`` rows).
OP_REWEIGHT = "reweight"  # weights, evolution memory_ops / memory_findings / memory_apply
OP_SUPERSEDE = "supersede"  # weights, evolution memory_apply
STATUS_APPLIED = "applied"  # weights, evolution memory_apply
STATUS_REVERTED = "reverted"  # weights, evolution memory_apply

# Outbox effect statuses after which an effect is never retried.
OUTBOX_TERMINAL_STATUSES = {"succeeded", "quarantined"}  # outbox/worker, outbox/settlement

# Graph predicates an extracted relation may use, with their Chinese labels.
PREDICATE_LABELS: Dict[str, str] = {
    "is_a": "属于类别",
    "part_of": "组成",
    "belongs_to": "隶属于",
    "responsible_for": "负责",
    "depends_on": "依赖",
    "uses": "使用",
    "alias_of": "别名为",
    "located_in": "位于",
    "produces": "产出",
    "constrained_by": "受约束于",
    "related_to": "关联",
}  # graph_contract, extractors/graph

# ── Paths and names ──────────────────────────────────────────────────────────

# Vector collection (Milvus) / table (pgvector) holding L2 memories; migration
# scripts and runtime share it, so renaming it orphans stored vectors.
MEMORY_COLLECTION_NAME = "hugagent_memories"  # backend, pgvector_store
