"""Community marketplace listing state (CE keeps list/delist; every enabled item is public)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.foundation.infra.time import utc_now
from features.marketplace.models import MarketplaceListingState
from sqlalchemy.orm import Session


def get_disabled_ids(db: Session, kind: str) -> set[str]:
    return {
        r[0] for r in db.query(MarketplaceListingState.item_id).filter(
            MarketplaceListingState.kind == kind, MarketplaceListingState.enabled.is_(False),
        ).all()
    }


def set_listing_enabled(
    db: Session, kind: str, item_id: str, enabled: bool, *, updated_by: Optional[str] = None,
) -> Dict[str, Any]:
    row = db.query(MarketplaceListingState).filter(
        MarketplaceListingState.kind == kind, MarketplaceListingState.item_id == item_id,
    ).first()
    if row is None:
        row = MarketplaceListingState(kind=kind, item_id=item_id)
        db.add(row)
    row.enabled, row.updated_at, row.updated_by = bool(enabled), utc_now(), updated_by
    db.commit()
    return {"kind": kind, "item_id": item_id, "enabled": bool(enabled)}


def annotate_and_filter(
    db: Session, kind: str, items: List[Dict[str, Any]], *, id_key: str,
    include_disabled: bool, viewer_user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    disabled = get_disabled_ids(db, kind)
    out: List[Dict[str, Any]] = []
    for item in items:
        enabled = str(item.get(id_key)) not in disabled
        if not include_disabled and not enabled:
            continue
        item["market_enabled"], item["visibility"] = enabled, "public"
        out.append(item)
    return out


def ensure_item_visible(db: Session, kind: str, item_id: str, user_id: Optional[str], *, resource: str) -> None:
    """All enabled CE marketplace items are visible."""


__all__ = ["annotate_and_filter", "ensure_item_visible", "get_disabled_ids", "set_listing_enabled"]
