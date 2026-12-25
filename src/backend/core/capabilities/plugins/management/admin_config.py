"""Read and write a plugin's admin-level configuration."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from core.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.capabilities.plugins.packaging import sources as plugin_sources
from core.capabilities.plugins.packaging.importer import ext_or_top as _ext_or_top, manifest_extensions, normalize_admin_config


def _bundle_manifest(slug: str) -> Dict[str, Any]:
    """The bundled plugin.json, without reading the rest of the package.

    Imported plugins have no bundle on disk and yield an empty manifest.
    """
    plugin_dir = plugin_sources.resolve_plugin_dir(slug)
    if plugin_dir is None:
        return {}
    try:
        manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return manifest if isinstance(manifest, dict) else {}


def _admin_config_for_slug(slug: str) -> Optional[Dict[str, Any]]:
    """The admin_config declaration of a bundled plugin; None if absent."""
    manifest = _bundle_manifest(slug)
    return normalize_admin_config(manifest, manifest_extensions(manifest))


def _bundle_manifest_value(slug: str, key: str) -> Any:
    """One platform field of the bundled manifest."""
    manifest = _bundle_manifest(slug)
    return _ext_or_top(manifest, manifest_extensions(manifest), key)


def connection_for_slug(slug: str) -> Optional[str]:
    """Read a plugin's account connection type by slug (e.g. dingtalk / lark); None if absent."""
    conn = _bundle_manifest_value(slug, "connection")
    return str(conn).strip() if conn else None


def _has_admin_config_for_slug(slug: str) -> bool:
    ac = _bundle_manifest_value(slug, "admin_config")
    return isinstance(ac, dict) and bool(ac.get("fields"))


def _admin_config_view(
    admin_config: Optional[Dict[str, Any]], *, with_values: bool
) -> Optional[Dict[str, Any]]:
    """Compute the current admin_config state.

    with_values=False (user side): only is_set + configured, **never real values**.
    with_values=True (admin editing): adds current values, a set secret as ``****``.
    """
    if not admin_config:
        return None
    from core.config.store.system_config import SystemConfigService

    svc = SystemConfigService.get_instance()
    fields: List[Dict[str, Any]] = []
    for f in admin_config.get("fields") or []:
        raw = svc.get(f["key"])
        is_set = bool((raw or "").strip())
        item = {
            "key": f["key"],
            "label": f["label"],
            "secret": f["secret"],
            "description": f["description"],
            "is_set": is_set,
        }
        if with_values:
            item["value"] = ("****" if is_set else "") if f["secret"] else (raw or "")
        fields.append(item)
    mode = admin_config.get("mode") or "all"
    ready = any if mode == "any" else all
    return {
        "mode": mode,
        "group": admin_config.get("group") or "",
        "hint": admin_config.get("hint") or "",
        "configured": bool(fields) and ready(f["is_set"] for f in fields),
        "fields": fields,
    }


def admin_config_configured(slug: str) -> Optional[bool]:
    """Whether a plugin's admin config is filled in; None when the plugin declares none.

    Lets the admin plugin list flag plugins that still need credentials without one
    ``/config`` request per plugin."""
    view = _admin_config_view(_admin_config_for_slug(slug), with_values=False)
    return None if view is None else bool(view["configured"])


def get_plugin_admin_config(slug: str) -> Dict[str, Any]:
    """Admin side: get a plugin's admin config (schema + current values, secrets masked)."""
    ac = _admin_config_for_slug(slug)
    if not ac:
        raise ResourceNotFoundError("plugin_admin_config", slug)
    return _admin_config_view(ac, with_values=True)


def set_plugin_admin_config(
    slug: str, values: Dict[str, str], *, updated_by: str = "admin"
) -> Dict[str, Any]:
    """Admin side: write a plugin's admin config. Only field keys the plugin
    declared may be written (prevents privilege escalation into writing
    arbitrary SystemConfig); masked secret values (containing ``****``) are
    skipped by bulk_set and never overwrite the real value."""
    ac = _admin_config_for_slug(slug)
    if not ac:
        raise ResourceNotFoundError("plugin_admin_config", slug)
    allowed = {f["key"] for f in (ac.get("fields") or [])}
    items = [{"key": str(k), "value": v} for k, v in (values or {}).items() if k in allowed]
    if not items:
        raise BadRequestError(message="没有可写入的配置项（key 不属于该插件）")
    from core.config.store.system_config import SystemConfigService

    SystemConfigService.get_instance().bulk_set(items, updated_by=updated_by)
    return _admin_config_view(ac, with_values=True)
