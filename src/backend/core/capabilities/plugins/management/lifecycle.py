"""Uninstall plugins and toggle them or their components, globally or per user."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from core.capabilities.catalog.overrides import CatalogService
from core.capabilities.mcp.oauth import user_grants
from core.capabilities.plugins.management import change_effects
from core.capabilities.plugins.packaging import sources as plugin_sources
from core.capabilities.plugins.packaging.presentation import validate_icon
from core.capabilities.skills.store import write as skill_store
from core.foundation.db.models import AdminMcpServer, AdminSkill, InstalledPlugin
from core.foundation.harness.registry.packages import set_enabled
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.foundation.infra.time import utc_now
from sqlalchemy.orm import Session, load_only

logger = logging.getLogger(__name__)


def load_installation(
    db: Session,
    install_id: str,
    owner_user_id: Optional[str],
    error_msg: str,
    *,
    allow_global: bool = False,
) -> InstalledPlugin:
    row = db.query(InstalledPlugin).filter(InstalledPlugin.install_id == install_id).first()
    if row is None:
        raise ResourceNotFoundError("installed_plugin", install_id)
    if row.owner_user_id != owner_user_id and not (allow_global and row.owner_user_id is None):
        raise BadRequestError(message=error_msg)
    return row


def uninstall_plugin(
    db: Session, install_id: str, *, owner_user_id: Optional[str]
) -> Dict[str, Any]:
    row = load_installation(db, install_id, owner_user_id, "无权卸载该插件")
    slug = row.slug

    def owned(model):
        return (
            model.source_plugin == slug,
            model.owner_user_id == owner_user_id,
        )  # None renders IS NULL

    removed_skill_ids = skill_store.delete(
        db,
        db.query(AdminSkill)
        .options(load_only(AdminSkill.skill_id))
        .filter(*owned(AdminSkill))
        .all(),
    )
    user_grants.forget(
        db,
        [sid for (sid,) in db.query(AdminMcpServer.server_id).filter(*owned(AdminMcpServer))],
    )
    n_mcp = (
        db.query(AdminMcpServer).filter(*owned(AdminMcpServer)).delete(synchronize_session=False)
    )

    db.delete(row)
    db.commit()
    change_effects.refresh_after_change(owner_user_id, removed_skill_ids)
    change_effects.remove_plugin_from_store(slug)
    logger.info(
        "plugin_uninstalled: id=%s slug=%s skills=%d mcp=%d",
        install_id,
        slug,
        len(removed_skill_ids),
        n_mcp,
    )
    return {
        "install_id": install_id,
        "slug": slug,
        "removed_skills": len(removed_skill_ids),
        "removed_mcp": n_mcp,
    }


def set_plugin_enabled(
    db: Session, install_id: str, *, enabled: bool, owner_user_id: Optional[str]
) -> Dict[str, Any]:
    row = load_installation(db, install_id, owner_user_id, "无权操作该插件")

    set_enabled(db, row, enabled)
    cids = row.component_ids or {}
    skill_ids = plugin_sources.component_keys(cids, "skills")
    server_ids = plugin_sources.component_keys(cids, "mcp")
    if skill_ids:
        skill_store.set_enabled(
            db.query(AdminSkill)
            .options(load_only(AdminSkill.skill_id, AdminSkill.is_enabled))
            .filter(AdminSkill.skill_id.in_(skill_ids))
            .all(),
            enabled,
        )
    if server_ids:
        for srv in db.query(AdminMcpServer).filter(AdminMcpServer.server_id.in_(server_ids)).all():
            srv.is_enabled = bool(enabled) and srv.transport != "stdio"
    db.commit()
    change_effects.refresh_after_change(owner_user_id)
    return {"install_id": install_id, "enabled": enabled}


def set_plugin_component_enabled(
    db: Session,
    install_id: str,
    *,
    kind: str,
    component_id: str,
    enabled: bool,
    owner_user_id: Optional[str],
) -> Dict[str, Any]:
    if kind not in ("skill", "mcp"):
        raise BadRequestError(message=f"不支持的组件类型：{kind}")
    row = load_installation(db, install_id, owner_user_id, "无权操作该插件")
    cids = row.component_ids or {}
    if kind == "skill":
        if component_id not in plugin_sources.component_keys(cids, "skills"):
            raise BadRequestError(message="该技能不属于此插件")
        sk = db.query(AdminSkill).filter(AdminSkill.skill_id == component_id).first()
        if sk is None:
            raise ResourceNotFoundError("admin_skill", component_id)
        skill_store.set_enabled([sk], enabled)
        effective = sk.is_enabled
    else:
        if component_id not in plugin_sources.component_keys(cids, "mcp"):
            raise BadRequestError(message="该 MCP 不属于此插件")
        srv = db.query(AdminMcpServer).filter(AdminMcpServer.server_id == component_id).first()
        if srv is None:
            raise ResourceNotFoundError("admin_mcp_server", component_id)
        srv.is_enabled = bool(enabled) and srv.transport != "stdio"
        effective = srv.is_enabled
    db.commit()
    change_effects.refresh_after_change(owner_user_id)
    return {
        "install_id": install_id,
        "kind": kind,
        "component_id": component_id,
        "enabled": effective,
    }


def set_plugin_enabled_for_user(
    db: Session, install_id: str, *, enabled: bool, user_id: str
) -> Dict[str, Any]:
    row = load_installation(db, install_id, user_id, "无权操作该插件", allow_global=True)

    set_enabled(db, row, enabled, user_id)
    svc, cids = CatalogService(db), row.component_ids or {}
    svc.update_overrides(
        user_id,
        [
            (kind, component_id)
            for kind, group in (("skill", "skills"), ("mcp", "mcp"))
            for component_id in plugin_sources.component_keys(cids, group)
        ],
        enabled,
    )
    change_effects.refresh_after_change(user_id)
    return {"install_id": install_id, "enabled": enabled}


def set_installed_plugin_meta(
    db: Session,
    install_id: str,
    *,
    owner_user_id: Optional[str],
    display_name: Optional[str] = None,
    category: Optional[str] = None,
    icon: Optional[str] = None,
) -> Dict[str, Any]:
    row = load_installation(db, install_id, owner_user_id, "无权修改该插件")
    if display_name is not None and display_name.strip():
        row.name = display_name.strip()
    if category is not None:
        row.category = category.strip()
    if icon is not None:
        row.icon = validate_icon(icon) or None
    row.updated_at = utc_now()
    db.commit()
    return {
        "install_id": row.install_id,
        "slug": row.slug,
        "name": row.name,
        "category": row.category or "",
        "icon": row.icon,
    }
