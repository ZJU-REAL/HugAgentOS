"""Per-user evolution preferences, stored on the user record next to the memory switches.

Ontology binding has three modes, and "none" is a first-class choice: a deployment
without any domain pack would otherwise have every candidate rejected for
referencing undefined concepts.

* ``none``     — do not check candidates against any domain pack
* ``any``      — check against every active pack
* ``specific`` — check against one named pack
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from core.db.engine import SessionLocal
from core.db.json_merge import merge_json
from core.evolution.constants import (
    ASSET_MEMORY,
    ASSET_SKILL,
    ASSET_WORKFLOW,
    ONTOLOGY_MODES,
    ONTOLOGY_NONE,
    ONTOLOGY_SPECIFIC,
    PREFS_KEY,
)

logger = logging.getLogger(__name__)

# Which mechanisms this user lets the loop propose for them.
ALL_MECHANISMS = (ASSET_MEMORY, ASSET_SKILL, ASSET_WORKFLOW)

DEFAULTS: Dict[str, Any] = {
    # Off until the user consents in the first-run wizard: evolution reads their
    # whole episode history and writes back skills, prompt fragments and memory.
    "enabled": False,
    "ontology_mode": ONTOLOGY_NONE,
    "ontology_pack_id": "",
    "mechanisms": list(ALL_MECHANISMS),
    # Minimum times a pattern must recur before it may become a candidate.
    "min_support": 3,
    # Accept low-risk personal candidates without an explicit click.
    "auto_approve_low_risk": False,
}


def normalise(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Fill in defaults and reject impossible combinations.

    ``specific`` without a pack id (the pack was deleted) degrades to ``none`` rather
    than having every candidate rejected for an unresolvable reference.
    """
    prefs = {**DEFAULTS, **(raw or {})}

    mode = str(prefs.get("ontology_mode") or ONTOLOGY_NONE)
    if mode not in ONTOLOGY_MODES:
        mode = ONTOLOGY_NONE
    if mode == ONTOLOGY_SPECIFIC and not str(prefs.get("ontology_pack_id") or "").strip():
        mode = ONTOLOGY_NONE
    prefs["ontology_mode"] = mode
    if mode != ONTOLOGY_SPECIFIC:
        prefs["ontology_pack_id"] = ""

    mechanisms = [m for m in (prefs.get("mechanisms") or []) if m in ALL_MECHANISMS]
    prefs["mechanisms"] = mechanisms or list(ALL_MECHANISMS)

    # Not `or`: a stored 0 is a value the user set and clamps to the floor.
    raw_support = prefs.get("min_support")
    try:
        prefs["min_support"] = max(2, min(20, int(3 if raw_support is None else raw_support)))
    except (TypeError, ValueError):
        prefs["min_support"] = 3

    prefs["enabled"] = bool(prefs.get("enabled", False))
    prefs["auto_approve_low_risk"] = bool(prefs.get("auto_approve_low_risk", False))
    return prefs


def resolve_prefs(user_id: str) -> Dict[str, Any]:
    """Read a user's preferences, falling back to defaults. Never raises.

    Without the evolution-console permission evolution reads as off, whatever is stored,
    so granting the permission back restores the user's own earlier choice.
    """
    if not user_id:
        return normalise(None)
    try:
        from core.auth.capabilities import meta_has_capability
        from core.db.models import UserShadow

        with SessionLocal() as db:
            row = db.query(UserShadow).filter(UserShadow.user_id == user_id).first()
            metadata = (getattr(row, "extra_data", None) or {}) if row else {}
            prefs = normalise(metadata.get(PREFS_KEY))
            if prefs["enabled"] and not meta_has_capability(
                db, user_id, metadata, "can_use_evolution"
            ):
                prefs["enabled"] = False
        return prefs
    except Exception as exc:
        logger.debug("[evo-prefs] read failed for %s: %s", user_id, exc)
        return normalise(None)


def update_prefs(user_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
    """Merge a partial update and persist it."""
    from core.db.models import UserShadow

    with SessionLocal() as db:
        # Locked while the new value is worked out, and only this key is written: permissions and
        # other settings share the document.
        row = db.query(UserShadow.extra_data).filter(UserShadow.user_id == user_id).with_for_update().first()
        if row is None:
            raise ValueError(f"user not found: {user_id}")
        merged = normalise({**((row[0] or {}).get(PREFS_KEY) or {}), **(patch or {})})
        merge_json(db, UserShadow.extra_data, UserShadow.user_id == user_id, {PREFS_KEY: merged})
        db.commit()
    return merged


def available_ontology_packs() -> List[Dict[str, str]]:
    """Domain packs a user can bind to.

    Empty when none are configured; the UI must then say "no packs available" rather
    than hide the setting.
    """
    try:
        from core.db.models import OntologyPack

        with SessionLocal() as db:
            return [
                {
                    "pack_id": p.pack_id,
                    "name": getattr(p, "display_name", None) or p.pack_id,
                    "active": bool(getattr(p, "active_version_id", None)),
                }
                for p in db.query(OntologyPack).all()
            ]
    except Exception as exc:
        logger.debug("[evo-prefs] pack listing failed: %s", exc)
        return []
