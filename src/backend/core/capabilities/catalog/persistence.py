"""Durable administrator choices for catalogs using object storage."""

from __future__ import annotations

import os

from core.capabilities.constants import CATALOG_BUCKETS
from core.foundation.db import engine
from core.foundation.db.models import ContentBlock
from core.foundation.db.revisions import capability_revision
from core.foundation.infra.time import utc_now

BLOCK_ID = "catalog_admin_choices"


def enabled() -> bool:
    return os.getenv("STORAGE_TYPE", "local").lower() in ("s3", "oss", "obs")


def _merged(stored, choices, kind, item_id):
    """``stored`` with one item's switch, or one bucket's order, taken from ``choices``."""
    current = [c for c in stored.get(kind) or [] if isinstance(c, dict) and c.get("id")]
    wanted = {c["id"]: c for c in choices[kind]}
    if item_id is not None:
        if not current:
            current = choices[kind]
        bucket = [wanted[item_id] if c["id"] == item_id else c for c in current]
        if all(c["id"] != item_id for c in bucket):
            bucket.append(wanted[item_id])
    else:
        by_id = {c["id"]: c for c in current}
        bucket = [by_id.pop(i, c) for i, c in wanted.items()] + list(by_id.values())
    return {**choices, **{k: v for k, v in stored.items() if k in CATALOG_BUCKETS}, kind: bucket}


def save(data, *, kind=None, item_id=None):
    """Store the choices. ``kind`` names the bucket this write is about, ``item_id`` the item it
    switched (None: it reordered the bucket); everything else keeps what is stored now, which
    another administrator may have changed since ``data`` was read."""

    # Descriptions and executable configuration remain owned by their sources.
    choices = {
        kind: [
            {"id": str(item["id"]), "enabled": bool(item.get("enabled"))}
            for item in data.get(kind, [])
            if isinstance(item, dict) and item.get("id")
        ]
        for kind in CATALOG_BUCKETS
    }
    with engine.SessionLocal() as db:
        row = db.get(ContentBlock, BLOCK_ID, with_for_update=True)
        if row is not None and kind is not None and isinstance(row.payload, dict):
            choices = _merged(row.payload, choices, kind, item_id)
        if row is None:
            db.add(ContentBlock(id=BLOCK_ID, payload=choices, updated_at=utc_now()))
        else:
            row.payload = choices
            row.updated_at = utc_now()
        # Other workers rebuild their cached catalog from the new choices.
        capability_revision.mark_on_commit(db)
        db.commit()


def apply(data):
    """Put the stored switches and order on ``data``, in place."""
    with engine.SessionLocal() as db:
        row = db.get(ContentBlock, BLOCK_ID)
        choices = row.payload if row else {}
    if not isinstance(choices, dict):
        raise ValueError("Invalid persisted catalog choices")
    for kind in CATALOG_BUCKETS:
        by_id = {str(item["id"]): item for item in data.get(kind, [])}
        ordered = []
        for choice in choices.get(kind, []):
            item = by_id.pop(str(choice["id"]), None)
            if item is not None:
                item["enabled"] = bool(choice["enabled"])
                ordered.append(item)
        data[kind] = ordered + list(by_id.values())
