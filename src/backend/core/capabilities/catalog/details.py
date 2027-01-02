"""The text and icons users see on skill and connector cards; never written to the catalog."""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, Optional

from core.capabilities.skills.icons import get_skill_icons
from core.capabilities.skills.installation import strip_frontmatter
from core.capabilities.skills.loading import loader_factory
from core.foundation.config.user_intros import MCP_SERVER_USER_INTROS, SKILL_USER_INTROS
from core.foundation.db import engine
from core.foundation.db.models import AdminMcpServer, AdminSkill

_LOGGER = logging.getLogger(__name__)


def resolve_skill_detail(user_intro: Optional[str], raw: str) -> str:
    return str(user_intro or "").strip() or strip_frontmatter(raw)


def _skill_body(loader, sid: str) -> str:
    try:
        return strip_frontmatter(loader.read_skill_file(sid))
    except Exception as e:  # pragma: no cover
        _LOGGER.debug("skill body fallback read failed for %s: %s", sid, e)
        return ""


def _skill_card(loader, sid: str, metadata, admin_intro: Optional[str]) -> Dict[str, Any]:
    intro = str(admin_intro or "").strip() or SKILL_USER_INTROS.get(sid, "")
    return {
        "id": sid,
        "name": metadata.name,
        "description": metadata.description,
        "version": metadata.version,
        "tags": metadata.tags,
        "detail": intro or _skill_body(loader, sid),
    }


def _shared_skill_cards(skill_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """Cards with icons for the given skills; one whose id a user's private skill took has none."""
    try:
        loader = loader_factory.get_skill_loader()
        metadata = loader.load_all_metadata()
    except Exception as e:
        _LOGGER.warning(f"Failed to load dynamic skill specs: {e}")
        return {}

    known = [sid for sid in skill_ids if sid in metadata]
    rows: Dict[str, Any] = {}
    icons: Dict[str, str] = {}
    try:
        with engine.SessionLocal() as db:
            rows = {
                row.skill_id: row
                for row in db.query(
                    AdminSkill.skill_id, AdminSkill.user_intro, AdminSkill.owner_user_id
                ).filter(AdminSkill.skill_id.in_(known))
            }
            icons = get_skill_icons(db)
    except Exception as e:
        _LOGGER.debug("Could not load admin skill user_intros/icons from DB: %s", e)

    cards = {}
    for sid in known:
        row = rows.get(sid)
        if row is None or row.owner_user_id is None:
            intro = row.user_intro if row is not None else None
            cards[sid] = {
                **_skill_card(loader, sid, metadata[sid], intro),
                "icon": icons.get(sid, ""),
            }
    return cards


def get_skill_curated_detail(skill_id: str) -> Optional[Dict[str, Any]]:
    """The card of one skill, private ones included; None when no source has it."""
    sid = (skill_id or "").strip()
    if not sid:
        return None
    try:
        loader = loader_factory.get_skill_loader()
        metadata = loader.load_all_metadata().get(sid)
    except Exception as e:  # pragma: no cover
        _LOGGER.debug("get_skill_curated_detail: metadata load failed for %s: %s", sid, e)
        return None
    if metadata is None:
        return None
    intro = None
    try:
        with engine.SessionLocal() as db:
            intro = db.query(AdminSkill.user_intro).filter(AdminSkill.skill_id == sid).scalar()
    except Exception as e:  # pragma: no cover
        _LOGGER.debug("get_skill_curated_detail: user_intro lookup failed for %s: %s", sid, e)
    return _skill_card(loader, sid, metadata, intro)


def attach_runtime_details(data: Dict[str, Any]) -> None:
    """Fill in the detail text of the catalog's skills and connectors, in place."""
    cards = _shared_skill_cards([item["id"] for item in data["skills"]])
    for item in data["skills"]:
        if card := cards.get(item["id"]):
            item.update(
                name=card["name"],
                description=card["description"],
                desc=card["description"],
                version=card["version"],
            )
            item.update({key: card[key] for key in ("detail", "icon") if card[key]})

    intros: Dict[str, str] = {}
    try:
        with engine.SessionLocal() as db:
            intros = dict(
                db.query(AdminMcpServer.server_id, AdminMcpServer.user_intro)
                .filter(AdminMcpServer.owner_user_id.is_(None))
                .all()
            )
    except Exception as e:
        _LOGGER.debug("Could not load admin MCP rows from DB: %s", e)
    for item in data["mcp"]:
        sid = item["id"]
        if detail := intros.get(sid) or MCP_SERVER_USER_INTROS.get(sid, ""):
            item["detail"] = detail
        if not str(item["config"].get("server", "")).strip():
            item["config"]["server"] = sid
