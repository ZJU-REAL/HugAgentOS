"""Milvus collection names, field size limits and per-process collection cache for the private KB."""
from __future__ import annotations
from typing import Optional
from features.knowledge.constants import LEGACY_COLLECTION_NAME


# Collection this process reads and writes. Resolved once per process by
# ``vector_client.resolve_collection``; everything reads it at call time.
COLLECTION_NAME = LEGACY_COLLECTION_NAME

# "hnsw" | "ivf" | "lite": the active collection's kind; None until resolved.
ACTIVE_INDEX: Optional[str] = None

# True once the active collection is known to exist, so deletes and lookups skip
# has_collection. VERIFIED_COLLECTION_DIM (below) additionally means its dimension
# was checked, so writes and searches skip describe_collection too.
COLLECTION_EXISTS = False


VERIFIED_COLLECTION_DIM: Optional[int] = None
