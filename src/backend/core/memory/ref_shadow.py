"""Shadow mapping between external memory ids and stable local refs (GCE ticket 01).

L2/L3 memories are owned by the vector / graph store, which renumbers them on
merge and update.  Attribution needs to look at a run from weeks ago and say
"this memory was injected" — so it cannot key on an id the store is free to
change.  This module pins a content-derived ``ref_id`` that stays valid across
id churn, and records the external id alongside it purely as a breadcrumb.

Every entry point here is best-effort: retrieval sits on the user's critical
path and a bookkeeping failure must never surface as a failed turn.
"""

from __future__ import annotations

from core.memory.preview import sanitized_preview
from core.infra.time import utc_now

import hashlib
import logging
from typing import List, Optional

from sqlalchemy import func

from core.db.engine import SessionLocal
from core.db.models import MemoryRefShadow
from core.memory.retrieval_types import MemoryRetrievalResult
from core.memory.constants import LAYER_GRAPH

logger = logging.getLogger(__name__)

_PREVIEW_MAX = 160


def build_ref_id(*, layer: str, user_id: str, workspace_id: str, content_hash: str) -> str:
    """Deterministic ref id — same content always yields the same ref."""
    raw = f"{layer}|{user_id}|{workspace_id or 'default'}|{content_hash}"
    return "mref_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def record_retrieved_refs(
    result: MemoryRetrievalResult,
    *,
    user_id: str,
    workspace_id: str = "default",
    episode_id: Optional[str] = None,
) -> List[str]:
    """Upsert shadow rows for everything this retrieval surfaced.

    Returns the ref ids in injection order so the caller can attach them to a
    trace event without a second query.
    """
    if result.is_empty:
        return []

    seen: List[MemoryRefShadow] = [
        _shadow(
            layer=item.layer,
            user_id=user_id,
            workspace_id=item.workspace_id or workspace_id,
            content_hash=item.content_hash,
            external_id=item.memory_id,
            preview=sanitized_preview(item.content, max_chars=_PREVIEW_MAX),
        )
        for item in result.items
    ] + [
        _shadow(
            layer=LAYER_GRAPH,
            user_id=user_id,
            workspace_id=workspace_id,
            content_hash=relation.content_hash,
            # The graph store's stable relation id (grel_*). Without it
            # an L3 evidence ref cannot be resolved back to the Neo4j
            # edge it came from, which makes graph evidence unauditable.
            external_id=relation.relation_id or None,
            preview=sanitized_preview(
                f"{relation.source} → {relation.relationship} → {relation.target}",
                max_chars=_PREVIEW_MAX,
            ),
        )
        for relation in result.relations
        if relation.is_complete
    ]
    refs = [row.ref_id for row in seen]
    try:
        with SessionLocal() as db:
            _record_seen(db, seen, episode_id)
            db.commit()
    except Exception as exc:
        logger.debug("[memory-ref] shadow upsert failed, ignoring: %s", exc)
        return []
    return refs


def _shadow(
    *,
    layer: str,
    user_id: str,
    workspace_id: str,
    content_hash: str,
    external_id: Optional[str],
    preview: str,
) -> MemoryRefShadow:
    """The row a memory gets the first time it is retrieved."""
    return MemoryRefShadow(
        ref_id=build_ref_id(
            layer=layer, user_id=user_id, workspace_id=workspace_id, content_hash=content_hash
        ),
        layer=layer,
        user_id=user_id,
        workspace_id=workspace_id or "default",
        content_hash=content_hash,
        external_id=external_id,
        content_preview=preview,
    )


def _record_seen(db, seen: List[MemoryRefShadow], episode_id: Optional[str]) -> None:
    """Insert the refs not stored yet and count one more sighting of the others.

    One upsert per ref, in a fixed order: two turns surfacing the same new memory at once both
    count, and neither waits for the other in a circle.
    """
    from sqlalchemy.dialects import postgresql, sqlite

    now = utc_now()
    insert = (postgresql if db.get_bind().dialect.name == "postgresql" else sqlite).insert
    for new in sorted(seen, key=lambda row: row.ref_id):
        statement = insert(MemoryRefShadow).values(
            ref_id=new.ref_id, layer=new.layer, user_id=new.user_id, workspace_id=new.workspace_id,
            content_hash=new.content_hash, external_id=new.external_id, content_preview=new.content_preview,
            first_seen_episode_id=episode_id, first_seen_at=now, last_seen_at=now, seen_count=1,
        )
        db.execute(statement.on_conflict_do_update(
            index_elements=[MemoryRefShadow.ref_id],
            set_={
                "last_seen_at": now,
                "seen_count": func.coalesce(MemoryRefShadow.seen_count, 0) + 1,
                # Track id churn: the newest external id wins, but the ref itself is stable.
                "external_id": func.coalesce(statement.excluded.external_id, MemoryRefShadow.external_id),
                "first_seen_episode_id": func.coalesce(
                    MemoryRefShadow.first_seen_episode_id, statement.excluded.first_seen_episode_id
                ),
            },
        ))


def resolve_ref(
    *,
    user_id: str,
    content_hash: str,
    layer: str,
    workspace_id: str = "default",
) -> Optional[MemoryRefShadow]:
    """Recover the shadow row for a memory by content, ignoring external ids."""
    ref_id = build_ref_id(
        layer=layer, user_id=user_id, workspace_id=workspace_id, content_hash=content_hash
    )
    try:
        with SessionLocal() as db:
            return db.query(MemoryRefShadow).filter(MemoryRefShadow.ref_id == ref_id).first()
    except Exception as exc:
        logger.debug("[memory-ref] resolve failed: %s", exc)
        return None
