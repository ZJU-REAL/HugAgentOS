"""Product branding and page configuration stored as content."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from core.config.settings import settings
from core.db.models import ContentBlock
from core.files.constants import DICT_PAYLOAD_BLOCKS
from core.files.content import content_blocks_constants


def _commit_page_config(db: Session, row: ContentBlock, payload: dict[str, Any]) -> None:
    from sqlalchemy.orm.attributes import flag_modified

    row.payload = payload
    row.updated_at = datetime.now(timezone.utc)
    row.updated_by = "system_seed"
    flag_modified(row, "payload")
    db.commit()


def _read_page_config_payload() -> dict[str, Any]:
    from core.db.engine import SessionLocal

    db = SessionLocal()
    try:
        row = db.query(ContentBlock).filter(ContentBlock.id == "page_config").first()
        payload = (row.payload if row else {}) or {}
        return payload if isinstance(payload, dict) else {}
    finally:
        db.close()


def normalize_app_config(payload: Any) -> dict[str, Any]:
    """Normalize app_config payload to the canonical ``{"apps": [...]}`` shape."""
    if not isinstance(payload, dict) or not isinstance(payload.get("apps"), list):
        return {"apps": list(content_blocks_constants.DEFAULT_APP_CONFIG["apps"])}
    apps: list[dict[str, Any]] = []
    for item in payload["apps"]:
        if not isinstance(item, dict) or not (app_id := str(item.get("id") or "").strip()):
            continue
        apps.append({
            "id": app_id,
            "enabled": bool(item.get("enabled", True)),
            "name": str(item.get("name") or app_id),
            "description": str(item.get("description") or ""),
            "url": str(item.get("url") or ""),
            "icon": str(item.get("icon") or ""),
        })
    return {"apps": apps}


def default_payload(alias: str) -> Any:
    defaults = {
        "page_config": content_blocks_constants.DEFAULT_PAGE_CONFIG,
        "app_config": content_blocks_constants.DEFAULT_APP_CONFIG,
        "prompt_versions": content_blocks_constants.DEFAULT_PROMPT_VERSIONS,
    }
    if alias in defaults:
        return defaults[alias]
    return {} if alias in DICT_PAYLOAD_BLOCKS else []


def seed_page_config_if_missing(db: Session) -> bool:
    """Insert default page_config row if it does not yet exist. Returns True if inserted."""
    if db.query(ContentBlock).filter(ContentBlock.id == "page_config").first():
        return False
    db.add(ContentBlock(
        id="page_config", payload=content_blocks_constants.DEFAULT_PAGE_CONFIG,
        updated_at=datetime.now(timezone.utc), updated_by="system_seed",
    ))
    db.commit()
    return True


def enforce_ce_branding(db: Session) -> bool:
    """Keep the fixed CE product identity and auth policy consistent on startup."""
    if settings.edition.edition != "ce":
        return False
    row = db.query(ContentBlock).filter(ContentBlock.id == "page_config").first()
    if row is None or not isinstance(row.payload, dict):
        return False
    product_name = "HugAgentOS"
    payload = dict(row.payload)
    branding = dict(payload.get("branding") or {})
    navigation = dict(payload.get("navigation") or {})
    auth = dict(payload.get("auth") or {})
    admin_header = dict(navigation.get("admin_header") or {})
    admin_platform = dict(navigation.get("admin_platform") or {})
    desired_branding = {
        "product_name": product_name, "product_subtitle": "AI 智能助手",
        "page_title": product_name, "hero_title": f"你好，我是 {product_name}",
    }
    changed = (
        any(branding.get(k) != v for k, v in desired_branding.items())
        or admin_header.get("title") != f"{product_name} — 后台管理"
        or admin_platform.get("product_name") != product_name
        or auth.get("allow_register") is not False
    )
    if not changed:
        return False
    branding.update(desired_branding)
    admin_header["title"] = f"{product_name} — 后台管理"
    admin_platform["product_name"] = product_name
    navigation.update({"admin_header": admin_header, "admin_platform": admin_platform})
    auth["allow_register"] = False
    payload.update({"branding": branding, "navigation": navigation, "auth": auth})
    _commit_page_config(db, row, payload)
    return True


def backfill_navigation_entries(db: Session) -> int:
    """Patch existing page_config row with missing navigation entries and legacy renames."""
    row = db.query(ContentBlock).filter(ContentBlock.id == "page_config").first()
    if not row:
        return 0
    payload = row.payload if isinstance(row.payload, dict) else {}
    nav = payload.get("navigation")
    if not isinstance(nav, dict):
        return 0
    default_nav = content_blocks_constants.DEFAULT_PAGE_CONFIG["navigation"]
    changed = 0
    for entry in content_blocks_constants.NAV_BACKFILL_ENTRIES:
        key = entry["key"]
        bucket_field = "menu_items" if entry["bucket"] == "menu" else "sidebar_items"
        items = nav.get(bucket_field)
        already_placed = any(
            key in val for f in ("sidebar_items", "menu_items") if isinstance(val := nav.get(f), list)
        )
        if isinstance(items, list) and not already_placed:
            anchor = entry.get("insert_after")
            new_items = list(items)
            if anchor and anchor in new_items:
                new_items.insert(new_items.index(anchor) + 1, key)
            else:
                new_items.append(key)
            nav[bucket_field] = new_items
            changed += 1
        for field in ("panel_titles", "panel_subtitles"):
            target, text = nav.get(field), default_nav[field].get(key)
            if isinstance(target, dict) and key not in target and text:
                target[key] = text
                changed += 1

    for field, renames in content_blocks_constants.LEGACY_PANEL_TEXT_RENAMES.items():
        target = nav.get(field)
        if not isinstance(target, dict):
            continue
        for key, (legacy_values, new_text) in renames.items():
            if target.get(key) in legacy_values:
                target[key] = new_text
                changed += 1

    if changed:
        payload["navigation"] = nav
        _commit_page_config(db, row, payload)
    return changed


def backfill_login_logo(db: Session) -> bool:
    """Ensure ``branding.login_logo_url`` has an explicit value on older page_config rows."""
    row = db.query(ContentBlock).filter(ContentBlock.id == "page_config").first()
    payload = row.payload if row and isinstance(row.payload, dict) else None
    branding = payload.get("branding") if payload else None
    if not isinstance(branding, dict) or "login_logo_url" in branding:
        return False
    defaults = content_blocks_constants.DEFAULT_PAGE_CONFIG["branding"]
    custom_logo = (branding.get("logo_url") or defaults["logo_url"]) != defaults["logo_url"]
    branding["login_logo_url"] = "" if custom_logo else defaults["login_logo_url"]
    _commit_page_config(db, row, payload)
    return True


def resolve_login_branding(branding: dict[str, Any]) -> dict[str, str]:
    """Resolve the branding dict used by server-rendered login pages."""
    merged = {**content_blocks_constants.DEFAULT_PAGE_CONFIG["branding"], **branding}
    text = lambda key: str(merged.get(key) or "").strip()  # noqa: E731
    return {
        "product_name": text("product_name"),
        "favicon_url": text("favicon_url"),
        "login_logo_url": text("login_logo_url") or text("logo_url"),
        "login_background_url": text("login_background_url"),
    }


def get_branding_info() -> dict[str, str]:
    """Read login-page branding from page_config, falling back to defaults on error."""
    try:
        branding = _read_page_config_payload().get("branding", {})
        return resolve_login_branding(branding if isinstance(branding, dict) else {})
    except Exception:
        return resolve_login_branding({})


def is_register_allowed() -> bool:
    """Return whether self-service local-account registration is enabled."""
    if settings.edition.edition == "ce":
        return False
    try:
        auth = _read_page_config_payload().get("auth", {})
        val = auth.get("allow_register") if isinstance(auth, dict) else None
        return True if val is None else bool(val)
    except Exception:
        return True


def get_admin_platform_info() -> dict[str, str]:
    """Read ``page_config.navigation.admin_platform`` with legacy header fallback."""
    ap_def = content_blocks_constants.DEFAULT_PAGE_CONFIG["navigation"]["admin_platform"]
    defaults = {k: ap_def[k] for k in ("product_name", "content_label", "config_label", "apidoc_label")}
    try:
        nav = _read_page_config_payload().get("navigation", {})
        nav = nav if isinstance(nav, dict) else {}
        ap = nav.get("admin_platform") if isinstance(nav.get("admin_platform"), dict) else {}
        header = nav.get("admin_header")
        derived = (
            re.split(r"\s+[—-]\s+", header["title"])[0].strip()
            if isinstance(header, dict) and isinstance(header.get("title"), str) else ""
        )
        pick = lambda key, fb: v.strip() if isinstance(v := ap.get(key), str) and v.strip() else fb  # noqa: E731
        return {
            "product_name": pick("product_name", derived or defaults["product_name"]),
            "content_label": pick("content_label", defaults["content_label"]),
            "config_label": pick("config_label", defaults["config_label"]),
            "apidoc_label": pick("apidoc_label", defaults["apidoc_label"]),
        }
    except Exception:
        return defaults
