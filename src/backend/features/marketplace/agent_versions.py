"""Version-aware sources for the existing agent marketplace API."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

import features.marketplace.agent_catalog as market_owner_agent_catalog
import features.marketplace.agent_installation as market_owner_agent_installation
from features.marketplace import skill_versions
import features.marketplace.versions.store as store
from sqlalchemy.orm import Session


def get_agent_detail(db, slug):
    native = market_owner_agent_catalog.get_agent_detail(db, slug)
    return store.detail(db, "agent", slug, native)


def _resolve_market_entry(db, slug):
    native = market_owner_agent_installation.resolve_market_entry(db, slug)
    snapshot = store.active(db, "agent", slug)
    return json.loads(store.decode(snapshot)["agent.json"]) if snapshot else native


def install_marketplace_agent(
    db: Session,
    slug: str,
    *,
    owner_user_id: Optional[str],
    operator_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Install a marketplace sub-agent as a private clone (admin owner_user_id=None → global admin sub-agent)."""
    entry = _resolve_market_entry(db, slug)
    return market_owner_agent_installation.install_marketplace_agent(
        db,
        slug,
        owner_user_id=owner_user_id,
        operator_name=operator_name,
        entry=entry,
        install_skill=skill_versions.install_marketplace_skill,
    )
