"""Plugin marketplace: market metadata overrides, plugin listing and the listing switch."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from core.capabilities.constants import (
    BUILTIN_PLUGIN_MARKET_META,
    KIND_PLUGIN,
    PLUGIN_MARKET_META_BLOCK_ID,
    PLUGIN_MARKET_META_KEYS,
)
from core.capabilities.plugins.management import market_packages
from core.capabilities.plugins.packaging import sources as plugin_sources
from core.capabilities.plugins.packaging.presentation import overlay_market_meta, validate_icon
from core.foundation.db.models import ContentBlock, InstalledPlugin
from core.foundation.infra.exceptions import ResourceNotFoundError
from features.marketplace.models import PluginMarketPackage, PluginMarketSkillExclusion
from sqlalchemy.orm import Session, defer
from sqlalchemy.orm.attributes import flag_modified

logger = logging.getLogger(__name__)


def _market_meta_overrides(db: Optional[Session]) -> Dict[str, Dict[str, Any]]:
    if db is None:
        return {}
    row = db.query(ContentBlock).filter(ContentBlock.id == PLUGIN_MARKET_META_BLOCK_ID).first()
    payload = row.payload if row is not None and isinstance(row.payload, dict) else {}
    return {k: v for k, v in payload.items() if isinstance(v, dict)}


def _merge_meta(slug: str, override: Dict[str, Any]) -> Dict[str, Any]:
    meta = dict(BUILTIN_PLUGIN_MARKET_META.get(slug) or {})
    for k in PLUGIN_MARKET_META_KEYS:
        v = override.get(k)
        if isinstance(v, str) and v.strip():
            meta[k] = v.strip()
    return meta


def resolve_market_meta(db: Optional[Session], slug: str) -> Dict[str, Any]:
    return _merge_meta(slug, _market_meta_overrides(db).get(slug) or {})


def set_market_meta(
    db: Session, slug: str, *, display_name: Optional[str] = None, category: Optional[str] = None,
    icon: Optional[str] = None, updated_by: Optional[str] = None,
) -> Dict[str, Any]:
    if plugin_sources.resolve_plugin_dir(slug) is None and market_packages.market_row(db, slug) is None:
        raise ResourceNotFoundError("plugin", slug)
    row = db.query(ContentBlock).filter(ContentBlock.id == PLUGIN_MARKET_META_BLOCK_ID).first()
    payload = dict(row.payload or {}) if row is not None else {}
    entry = dict(payload.get(slug) or {})
    if icon is not None:
        icon = validate_icon(icon)
    for key, val in (("display_name", display_name), ("category", category), ("icon", icon)):
        if val is None:
            continue
        val = val.strip()
        if val:
            entry[key] = val
        else:
            entry.pop(key, None)
    if entry:
        payload[slug] = entry
    else:
        payload.pop(slug, None)
    if row is not None:
        row.payload, row.updated_by = payload, updated_by or "admin"
        flag_modified(row, "payload")
    else:
        db.add(ContentBlock(id=PLUGIN_MARKET_META_BLOCK_ID, payload=payload, updated_by=updated_by or "admin"))
    db.commit()
    logger.info("plugin_market_meta_set: slug=%s keys=%s", slug, sorted(entry.keys()))
    return {"slug": slug, **resolve_market_meta(db, slug)}


def list_plugins(db: Session, owner_user_id: Optional[str], *, include_disabled: bool = False) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    seen_slugs: set = set()
    for child in plugin_sources.iter_plugin_dirs():
        if meta := plugin_sources.scan_native_manifest(child):
            meta["source"] = "builtin"
            items.append(meta)
            seen_slugs.add(meta["slug"])
    for row in db.query(PluginMarketPackage).options(defer(PluginMarketPackage.package_b64)).order_by(PluginMarketPackage.created_at.desc()).all():
        if row.slug not in seen_slugs:
            items.append(market_packages.market_meta_dict(row))
            seen_slugs.add(row.slug)
    overrides = _market_meta_overrides(db)
    for it in items:
        overlay_market_meta(it, _merge_meta(it["slug"], overrides.get(it["slug"]) or {}))
    excl_by_slug: Dict[str, set] = {}
    for ex_slug, ex_name in db.query(PluginMarketSkillExclusion.slug, PluginMarketSkillExclusion.skill_name).all():
        excl_by_slug.setdefault(ex_slug, set()).add(ex_name)
    if excl_by_slug:
        for it in items:
            if n_excl := len(excl_by_slug.get(it["slug"], ())):
                it["skills_count"] = max(0, int(it.get("skills_count") or 0) - n_excl)
    if items:
        install_ids = {it["slug"]: plugin_sources.make_plugin_install_id(it["slug"], owner_user_id) for it in items}
        present = {r[0] for r in db.query(InstalledPlugin.install_id).filter(InstalledPlugin.install_id.in_(list(install_ids.values()))).all()}
        for it in items:
            it["installed"] = install_ids[it["slug"]] in present
    from features.marketplace import edition as ml
    return ml.annotate_and_filter(db, KIND_PLUGIN, items, id_key="slug", include_disabled=include_disabled, viewer_user_id=owner_user_id)


def set_plugin_market_enabled(db: Session, slug: str, enabled: bool, *, updated_by: Optional[str] = None) -> Dict[str, Any]:
    from features.marketplace import edition as ml
    res = ml.set_listing_enabled(db, KIND_PLUGIN, slug, enabled, updated_by=updated_by)
    logger.info("plugin_market_listing: slug=%s enabled=%s", slug, enabled)
    return res
