"""A local reference for every memory that was ever retrieved.

The vector and graph stores own L2/L3 memories and renumber them on merge and update. Attribution
looks at a run from weeks ago and asks which memory was injected, so it cannot key on such an id.
``ref_id`` is derived from the content instead; the store's id is kept beside it as a breadcrumb.
The table is ``memory_ref_shadow``.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Dict, List, Optional

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import MemoryRefShadow
from core.foundation.infra.time import utc_now
from core.memory.constants import LAYER_GRAPH
from core.memory.recall.types import MemoryRetrievalResult
from core.memory.sanitizer import sanitized_preview
from sqlalchemy import func
from sqlalchemy.dialects import postgresql, sqlite

logger = logging.getLogger(__name__)

_PREVIEW_MAX = 160


def build_ref_id(*, layer: str, user_id: str, workspace_id: str, content_hash: str) -> str:
    """Deterministic ref id — same content always yields the same ref."""
    raw = f"{layer}|{user_id}|{workspace_id or 'default'}|{content_hash}"
    return "mref_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def record_retrieved_refs(
    result: MemoryRetrievalResult, *, user_id: str, workspace_id: str = "default"
) -> List[str]:
    """Count one more sighting of everything this retrieval surfaced; the ref ids, in its order.

    Bookkeeping on the user's critical path: a failure is logged and answers with no refs.
    """
    seen = [
        (i.layer, i.workspace_id or workspace_id, i.content_hash, i.memory_id, i.content)
        for i in result.items
    ] + [
        (
            LAYER_GRAPH,
            workspace_id,
            r.content_hash,
            r.relation_id or None,  # how L3 evidence is traced back to its Neo4j edge
            f"{r.source} → {r.relationship} → {r.target}",
        )
        for r in result.relations
        if r.is_complete
    ]
    if not seen:
        return []
    try:
        now, refs, rows = utc_now(), [], {}
        for layer, workspace, content_hash, external_id, text in seen:
            ref_id = build_ref_id(
                layer=layer, user_id=user_id, workspace_id=workspace, content_hash=content_hash
            )
            refs.append(ref_id)
            if ref_id in rows:  # the same text stored twice is one memory
                rows[ref_id]["seen_count"] += 1
                rows[ref_id]["external_id"] = external_id or rows[ref_id]["external_id"]
                continue
            rows[ref_id] = dict(
                ref_id=ref_id,
                layer=layer,
                user_id=user_id,
                workspace_id=workspace or "default",
                content_hash=content_hash,
                external_id=external_id,
                content_preview=sanitized_preview(text, max_chars=_PREVIEW_MAX),
                first_seen_at=now,
                last_seen_at=now,
                seen_count=1,
            )
        with SessionLocal() as db:
            db.execute(_upsert(db, rows))
            db.commit()
        return refs
    except Exception as exc:
        logger.debug("[memory-ref] shadow upsert failed, ignoring: %s", exc)
        return []


def _upsert(db, rows: Dict[str, dict]):
    """One statement, its rows in a fixed order: two turns surfacing the same memories at once both
    count, and neither waits for the other in a circle."""
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    statement = dialect.insert(MemoryRefShadow).values([rows[ref_id] for ref_id in sorted(rows)])
    stored, new = MemoryRefShadow, statement.excluded
    return statement.on_conflict_do_update(
        index_elements=[stored.ref_id],
        set_={
            "last_seen_at": new.last_seen_at,
            "seen_count": func.coalesce(stored.seen_count, 0) + new.seen_count,
            # Track id churn: the newest external id wins, but the ref itself is stable.
            "external_id": func.coalesce(new.external_id, stored.external_id),
        },
    )


def resolve_ref(
    *, user_id: str, content_hash: str, layer: str, workspace_id: str = "default"
) -> Optional[MemoryRefShadow]:
    """Recover the shadow row for a memory by content, ignoring external ids."""
    ref_id = build_ref_id(
        layer=layer, user_id=user_id, workspace_id=workspace_id, content_hash=content_hash
    )
    try:
        with SessionLocal() as db:
            return db.get(MemoryRefShadow, ref_id)
    except Exception as exc:
        logger.debug("[memory-ref] resolve failed: %s", exc)
        return None
