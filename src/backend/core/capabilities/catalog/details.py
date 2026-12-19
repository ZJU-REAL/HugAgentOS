"""User-facing skill/MCP metadata enrichment; never writes the static catalog."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

_LOGGER = logging.getLogger(__name__)


def _private_skill_ids() -> set:
    try:
        from core.db.engine import SessionLocal
        from core.db.models import AdminSkill

        with SessionLocal() as db:
            return {row[0] for row in db.query(AdminSkill.skill_id).filter(AdminSkill.owner_user_id.isnot(None)).all()}
    except Exception:
        return set()


def skill_body_from_raw(raw: str) -> str:
    if not raw:
        return ""
    try:
        from core.capabilities.skills.registry import split_frontmatter

        try:
            _, body = split_frontmatter(raw)
        except Exception:
            return raw.strip()
        return (body or "").strip()
    except Exception as e:  # pragma: no cover
        _LOGGER.debug("skill body fallback parse failed: %s", e)
        return ""


def resolve_skill_detail(user_intro: Optional[str], raw: str) -> str:
    return str(user_intro or "").strip() or skill_body_from_raw(raw)


def _skill_body_fallback(loader, sid: str) -> str:
    try:
        return skill_body_from_raw(loader._backend.read_skill_file(sid))
    except Exception as e:  # pragma: no cover
        _LOGGER.debug("skill body fallback read failed for %s: %s", sid, e)
        return ""


def _skill_card(loader, sid: str, metadata, admin_intro: str) -> Dict[str, Any]:
    from core.config.user_intros import SKILL_USER_INTROS

    return {
        "id": sid, "name": metadata.name, "description": metadata.description,
        "version": metadata.version, "tags": metadata.tags,
        "detail": admin_intro or SKILL_USER_INTROS.get(sid, "") or _skill_body_fallback(loader, sid),
    }


def _load_dynamic_skill_specs() -> Dict[str, Dict[str, Any]]:
    try:
        from core.capabilities.skills.loader_factory import get_skill_loader

        loader = get_skill_loader()
        metadata_map = loader.load_all_metadata()
    except Exception as e:
        _LOGGER.warning(f"Failed to load dynamic skill specs: {e}")
        return {}

    db_user_intros: Dict[str, str] = {}
    skill_icons: Dict[str, str] = {}
    try:
        from core.capabilities.skills.icons import get_skill_icons
        from core.db.engine import SessionLocal
        from core.db.models import AdminSkill

        with SessionLocal() as db:
            for sid, intro in db.query(AdminSkill.skill_id, AdminSkill.user_intro).all():
                if ni := str(intro or "").strip():
                    db_user_intros[sid] = ni
            skill_icons = get_skill_icons(db)
    except Exception as e:
        _LOGGER.debug("Could not load admin skill user_intros/icons from DB: %s", e)

    private_ids = _private_skill_ids()
    return {
        sid: {**_skill_card(loader, sid, meta, db_user_intros.get(sid, "")), "icon": skill_icons.get(sid, "")}
        for sid, meta in metadata_map.items()
        if sid not in private_ids
    }


def get_skill_curated_detail(skill_id: str) -> Optional[Dict[str, Any]]:
    sid = (skill_id or "").strip()
    if not sid:
        return None
    try:
        from core.capabilities.skills.loader_factory import get_skill_loader

        loader = get_skill_loader()
        metadata = loader.load_all_metadata().get(sid)
    except Exception as e:  # pragma: no cover
        _LOGGER.debug("get_skill_curated_detail: metadata load failed for %s: %s", sid, e)
        return None
    return _skill_card(loader, sid, metadata, _admin_user_intro(sid)) if metadata is not None else None


def _admin_user_intro(sid: str) -> str:
    try:
        from core.db.engine import SessionLocal
        from core.db.models import AdminSkill

        with SessionLocal() as db:
            return str(db.query(AdminSkill.user_intro).filter(AdminSkill.skill_id == sid).scalar() or "").strip()
    except Exception as e:  # pragma: no cover
        _LOGGER.debug("get_skill_curated_detail: user_intro lookup failed for %s: %s", sid, e)
        return ""


def _load_dynamic_mcp_specs() -> Dict[str, Dict[str, str]]:
    try:
        from core.config.display_names import MCP_SERVER_DESCRIPTIONS, MCP_SERVER_DISPLAY_NAMES
        from core.config.mcp_config import MCP_SERVERS
    except Exception as e:
        _LOGGER.warning(f"Failed to load MCP configs: {e}")
        return {}
    try:
        from core.config.user_intros import MCP_SERVER_USER_INTROS
    except Exception:
        MCP_SERVER_USER_INTROS = {}

    db_user_intros: Dict[str, str] = {}
    enabled_admin_only_rows: list = []
    try:
        from core.db.engine import SessionLocal
        from core.db.models import AdminMcpServer

        with SessionLocal() as db:
            for row in db.query(AdminMcpServer).filter(AdminMcpServer.owner_user_id.is_(None)).all():
                if row.user_intro:
                    db_user_intros[row.server_id] = row.user_intro
                if row.is_enabled and row.server_id not in MCP_SERVERS:
                    enabled_admin_only_rows.append(row)
    except Exception as e:
        _LOGGER.debug("Could not load admin MCP rows from DB: %s", e)

    result = {
        sid: {
            "id": sid, "name": MCP_SERVER_DISPLAY_NAMES.get(sid, sid),
            "description": MCP_SERVER_DESCRIPTIONS.get(sid, f"MCP 服务：{sid}"),
            "detail": db_user_intros.get(sid) or MCP_SERVER_USER_INTROS.get(sid, ""),
        }
        for sid in MCP_SERVERS
    }
    for row in enabled_admin_only_rows:
        sid = row.server_id
        result[sid] = {
            "id": sid, "name": row.display_name or sid,
            "description": row.description or f"MCP 服务：{sid}",
            "detail": row.user_intro or MCP_SERVER_USER_INTROS.get(sid, ""),
        }
    return result


def _attach_runtime_details(data: Dict[str, Any]) -> None:
    skill_specs = _load_dynamic_skill_specs()
    for item in (data.get("skills") if isinstance(data.get("skills"), list) else ()):
        if isinstance(item, dict) and (spec := skill_specs.get(str(item.get("id", "")).strip())):
            item["name"], item["description"], item["desc"], item["version"] = (
                spec["name"], spec["description"], spec["description"], spec["version"],
            )
            if spec["detail"]:
                item["detail"] = spec["detail"]
            if spec.get("icon"):
                item["icon"] = spec["icon"]

    mcp_specs = _load_dynamic_mcp_specs()
    for item in (data.get("mcp") if isinstance(data.get("mcp"), list) else ()):
        if isinstance(item, dict) and (sid := str(item.get("id", "")).strip()) and (spec := mcp_specs.get(sid)):
            if not str(item.get("name", "")).strip():
                item["name"] = spec["name"]
            if not str(item.get("description", "")).strip():
                item["description"] = spec["description"]
            if not str(item.get("desc", "")).strip():
                item["desc"] = str(item.get("description") or spec["description"])
            if spec["detail"]:
                item["detail"] = spec["detail"]
            cfg = item.get("config")
            if not isinstance(cfg, dict):
                item["config"] = {"server": sid}
            elif not str(cfg.get("server", "")).strip():
                cfg["server"] = sid
