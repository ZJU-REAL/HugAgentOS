"""User-facing skill/MCP metadata enrichment; never writes the static catalog."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional


_LOGGER = logging.getLogger(__name__)


def _private_skill_ids() -> set:
    """Set of private skill ids in admin_skills owned by some user (owner_user_id non-null).

    These skills don't enter the global catalog (injected per current user only by /v1/catalog),
    but the loader can still resolve / materialize / register them by id (owner verification
    happens at the request layer).
    """
    try:
        from core.db.engine import SessionLocal
        from core.db.models import AdminSkill

        with SessionLocal() as db:
            return {
                row[0]
                for row in db.query(AdminSkill.skill_id)
                .filter(AdminSkill.owner_user_id.isnot(None))
                .all()
            }
    except Exception:
        return set()


def skill_body_from_raw(raw: str) -> str:
    """Take the "body" from the full SKILL.md text as the detail fallback (frontmatter stripped).

    Externally imported skills usually have no separately written "user intro"; rather than
    showing "no details", show the user the full SKILL.md body directly. name/description/tags/version
    from the frontmatter are already displayed separately in the card header, so only the body
    (the markdown after ``---``) is taken here, avoiding rendering raw YAML. Without valid
    frontmatter, fall back to the full text; on empty/exception fall back to empty string
    (preserving the original "no details" behavior).
    """
    if not raw:
        return ""
    try:
        from core.capabilities.skills.registry import split_frontmatter

        try:
            _, body = split_frontmatter(raw)
        except Exception:
            # Without valid frontmatter, use the full text directly
            return raw.strip()
        return (body or "").strip()
    except Exception as e:  # pragma: no cover - defensive
        _LOGGER.debug("skill body fallback parse failed: %s", e)
        return ""


def resolve_skill_detail(user_intro: Optional[str], raw: str) -> str:
    """Return the explicit user intro, or the SKILL.md body when it is blank.

    Whitespace-only input counts as empty.  Marketplace summaries and the
    developer-facing frontmatter description are deliberately not considered
    here: they are card metadata, not a substitute for a user introduction.
    """
    intro = str(user_intro or "").strip()
    return intro or skill_body_from_raw(raw)


def _skill_body_fallback(loader, sid: str) -> str:
    """Read the full SKILL.md by skill_id and take the body (detail fallback). See skill_body_from_raw."""
    try:
        raw = loader._backend.read_skill_file(sid)
    except Exception as e:  # pragma: no cover - defensive
        _LOGGER.debug("skill body fallback read failed for %s: %s", sid, e)
        return ""
    return skill_body_from_raw(raw)


def _skill_card(loader, sid: str, metadata, admin_intro: str) -> Dict[str, Any]:
    """One skill's card: the fields and detail priority both the catalog and load_skill show.

    Detail: admin ``user_intro`` → built-in ``SKILL_USER_INTROS`` → SKILL.md body → "".
    """
    from core.config.user_intros import SKILL_USER_INTROS

    detail = admin_intro or SKILL_USER_INTROS.get(sid, "") or _skill_body_fallback(loader, sid)
    return {
        "id": sid,
        "name": metadata.name,
        "description": metadata.description,
        "version": metadata.version,
        "tags": metadata.tags,
        "detail": detail,
    }


def _load_dynamic_skill_specs() -> Dict[str, Dict[str, Any]]:
    """Load dynamic skill metadata + user-facing intro markdown.

    The ``detail`` field powers the capability-center detail page; its priority
    is ``_skill_card``'s. An empty detail makes the frontend show "暂无详情".
    """
    try:
        from core.capabilities.skills.loader_factory import get_skill_loader

        loader = get_skill_loader()
        metadata_map = loader.load_all_metadata()
    except Exception as e:
        _LOGGER.warning(f"Failed to load dynamic skill specs: {e}")
        return {}

    # Admin DB overrides for user_intro (skill_id → markdown) + skill icon mapping
    db_user_intros: Dict[str, str] = {}
    skill_icons: Dict[str, str] = {}
    try:
        from core.db.engine import SessionLocal
        from core.db.models import AdminSkill
        from core.capabilities.skills.icons import get_skill_icons

        with SessionLocal() as db:
            for sid, intro in db.query(AdminSkill.skill_id, AdminSkill.user_intro).all():
                normalized_intro = str(intro or "").strip()
                if normalized_intro:
                    db_user_intros[sid] = normalized_intro
            skill_icons = get_skill_icons(db)
    except Exception as e:
        _LOGGER.debug("Could not load admin skill user_intros/icons from DB: %s", e)

    _private_ids = _private_skill_ids()
    result: Dict[str, Dict[str, Any]] = {}
    for sid, metadata in metadata_map.items():
        if sid in _private_ids:
            continue  # private skills don't enter the global catalog (injected per user by /v1/catalog)
        card = _skill_card(loader, sid, metadata, db_user_intros.get(sid, ""))
        card["icon"] = skill_icons.get(sid, "")
        result[sid] = card
    return result


def get_skill_curated_detail(skill_id: str) -> Optional[Dict[str, Any]]:
    """One skill's card for the load_skill tool result, built for that skill alone.

    The same ``_skill_card`` as the catalog (minus the icon, which the card does
    not show), but private skills are
    included: the reader already loaded the skill. Metadata comes from the
    loader's warm cache; the database is asked for this skill's intro, and for
    its SKILL.md only when no intro exists. Blocking: call it off the event loop.
    Returns None when the skill is unknown.
    """
    sid = (skill_id or "").strip()
    if not sid:
        return None
    try:
        from core.capabilities.skills.loader_factory import get_skill_loader

        loader = get_skill_loader()
        metadata = loader.load_all_metadata().get(sid)
    except Exception as e:  # pragma: no cover - defensive
        _LOGGER.debug("get_skill_curated_detail: metadata load failed for %s: %s", sid, e)
        return None
    if metadata is None:
        return None

    return _skill_card(loader, sid, metadata, _admin_user_intro(sid))


def _admin_user_intro(sid: str) -> str:
    """The admin-written intro of one skill ("" when absent or unreadable)."""
    try:
        from core.db.engine import SessionLocal
        from core.db.models import AdminSkill

        with SessionLocal() as db:
            intro = db.query(AdminSkill.user_intro).filter(AdminSkill.skill_id == sid).scalar()
    except Exception as e:  # pragma: no cover - defensive
        _LOGGER.debug("get_skill_curated_detail: user_intro lookup failed for %s: %s", sid, e)
        return ""
    return str(intro or "").strip()


def _load_dynamic_mcp_specs() -> Dict[str, Dict[str, str]]:
    """Load dynamic MCP specs (names + user-facing intro).

    The ``detail`` field is **not** the raw server.py docstring listing — that
    is developer-facing. ``detail`` is the user_intro markdown shown in the
    capability-center detail page. Priority:

      1. ``AdminMcpServer.user_intro``       (admin override, highest)
      2. ``MCP_SERVER_USER_INTROS[sid]``     (built-in default)
      3. ``""``                              (frontend shows "暂无介绍")
    """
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

    # Admin DB user_intro overrides apply regardless of is_enabled — even a
    # temporarily disabled server should still display the admin-curated
    # intro when re-enabled or browsed.
    db_user_intros: Dict[str, str] = {}
    # Enabled admin-only rows (i.e. server_ids NOT in MCP_SERVERS) get appended
    # for runtime detail lookups. They are not persisted into catalog.json.
    enabled_admin_only_rows: list = []
    try:
        from core.db.engine import SessionLocal
        from core.db.models import AdminMcpServer

        with SessionLocal() as db:
            # Only look at public MCPs (owner_user_id null). User-private MCPs don't enter the
            # global catalog; the /v1/catalog route injects them separately per current user.
            for row in (
                db.query(AdminMcpServer).filter(AdminMcpServer.owner_user_id.is_(None)).all()
            ):
                if row.user_intro:
                    db_user_intros[row.server_id] = row.user_intro
                if row.is_enabled and row.server_id not in MCP_SERVERS:
                    enabled_admin_only_rows.append(row)
    except Exception as e:
        _LOGGER.debug("Could not load admin MCP rows from DB: %s", e)

    result: Dict[str, Dict[str, str]] = {}
    for sid in MCP_SERVERS.keys():
        result[sid] = {
            "id": sid,
            "name": MCP_SERVER_DISPLAY_NAMES.get(sid, sid),
            "description": MCP_SERVER_DESCRIPTIONS.get(sid, f"MCP 服务：{sid}"),
            "detail": db_user_intros.get(sid) or MCP_SERVER_USER_INTROS.get(sid, ""),
        }

    # Append enabled admin-only MCP servers (those whose server_id isn't in the
    # static MCP_SERVERS dict) for runtime detail lookups only.
    for row in enabled_admin_only_rows:
        sid = row.server_id
        result[sid] = {
            "id": sid,
            "name": row.display_name or sid,
            "description": row.description or f"MCP 服务：{sid}",
            "detail": row.user_intro or MCP_SERVER_USER_INTROS.get(sid, ""),
        }

    return result


def _attach_runtime_details(data: Dict[str, Any]) -> None:
    """Attach dynamic runtime details for skills and mcp without persisting."""
    skill_specs = _load_dynamic_skill_specs()
    skills_node = data.get("skills")
    if isinstance(skills_node, list):
        for item in skills_node:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id", "")).strip()
            spec = skill_specs.get(sid)
            if not spec:
                continue
            # Always sync name/description/version from dynamic source
            item["name"] = spec["name"]
            if spec["detail"]:
                item["detail"] = spec["detail"]
            if spec.get("icon"):
                item["icon"] = spec["icon"]
            item["description"] = spec["description"]
            item["desc"] = spec["description"]
            item["version"] = spec["version"]

    mcp_specs = _load_dynamic_mcp_specs()
    mcp_node = data.get("mcp")
    if isinstance(mcp_node, list):
        for item in mcp_node:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id", "")).strip()
            spec = mcp_specs.get(sid)
            if not spec:
                continue
            # Preserve explicit catalog.json labels/descriptions so manual edits
            # remain visible in the frontend. Runtime MCP metadata still fills
            # blanks and provides the dynamic detail block below.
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
