from __future__ import annotations
from core.foundation.infra.time import utc_now
from typing import List
from features.marketplace.mcp_catalog import CURATED_MCP_MARKET_ITEMS
from core.foundation.db.models import AdminMcpServer
from features.marketplace.models import McpMarketInstallation, McpMarketItem, McpMarketVersion
from features.marketplace import edition as ml
from core.capabilities.mcp.tool_metadata import tool_snapshot_hash
from sqlalchemy.orm import Session
from features.marketplace import mcp_validation
from core.capabilities.constants import KIND_MCP

# listing_notice key: what an administrator changed on an official template, so that following the
# definitions shipped with the code leaves it alone. Text fields by name; "auth" for the sign-in setup.
_ADMIN_FIELDS = "admin_fields"
_TEXT_FIELDS = ("display_name", "description", "user_intro", "icon")

def _definition_auth(definition) -> tuple:
    schema = list(definition["auth_schema"])
    return schema, mcp_validation.normalize_auth_config(definition["auth_config"], schema)

def note_admin_edits(item: McpMarketItem, version: McpMarketVersion, *, auth_changed: bool) -> None:
    """Record which fields now differ from the shipped definition. The caller commits."""
    definition = next((d for d in CURATED_MCP_MARKET_ITEMS if d["slug"] == item.slug), None)
    if definition is None:
        return
    notice = dict(version.listing_notice or {})
    edited = {key for key in _TEXT_FIELDS if (getattr(item, key) or "") != str(definition[key])}
    matches = (list(version.auth_schema or []), dict(version.auth_config or {})) == _definition_auth(definition)
    if not matches and (auth_changed or "auth" in (notice.get(_ADMIN_FIELDS) or [])):
        edited.add("auth")
    notice.pop(_ADMIN_FIELDS, None)
    version.listing_notice = {**notice, _ADMIN_FIELDS: sorted(edited)} if edited else notice

def ensure_curated_market_items(db: Session) -> List[str]:
    """Seed credential-free official templates once, without resurrecting deletions."""
    seeded: List[str] = []
    updated = False
    now = utc_now()
    slugs = [str(definition["slug"]) for definition in CURATED_MCP_MARKET_ITEMS]
    items = {item.slug: item for item in db.query(McpMarketItem).filter(McpMarketItem.slug.in_(slugs))}
    version_ids = [item.latest_version_id for item in items.values() if item.deleted_at is None]
    versions = {
        version.version_id: version
        for version in db.query(McpMarketVersion).filter(McpMarketVersion.version_id.in_(version_ids))
    }
    for definition in CURATED_MCP_MARKET_ITEMS:
        slug = str(definition["slug"])
        # Soft-deleted rows deliberately count as existing: an administrator's
        # removal choice must survive application restarts.
        existing_item = items.get(slug)
        if existing_item and existing_item.deleted_at is not None:
            continue
        schema, auth_config = _definition_auth(definition)
        notice = {
            "discovery_mode": "per_install",
            "install_notice": str(definition.get("install_notice") or ""),
            "docs_url": str(definition["docs_url"]),
        }
        texts = {key: str(definition[key]) for key in _TEXT_FIELDS}
        if existing_item:
            existing_version = versions.get(existing_item.latest_version_id)
            if not existing_version or existing_version.approved_by != "system-curated":
                continue
            notice = {**(existing_version.listing_notice or {}), **notice}
            kept = notice.get(_ADMIN_FIELDS) or []
            texts = {key: getattr(existing_item, key) or "" if key in kept else value for key, value in texts.items()}
            if "auth" in kept:
                schema = list(existing_version.auth_schema or [])
                auth_config = dict(existing_version.auth_config or {})
            if (
                list(existing_version.auth_schema or []) == schema
                and dict(existing_version.auth_config or {}) == auth_config
                and dict(existing_version.listing_notice or {}) == notice
                and all((getattr(existing_item, key) or "") == value for key, value in texts.items())
            ):
                continue
            existing_version.auth_schema = schema
            existing_version.auth_config = auth_config
            existing_version.listing_notice = notice
            previous_name = existing_item.display_name
            for key, value in texts.items():
                setattr(existing_item, key, value)
            existing_item.updated_at = now
            server_ids = [
                row.server_id
                for row in db.query(McpMarketInstallation).filter(McpMarketInstallation.slug == slug).all()
            ]
            if server_ids:
                servers = db.query(AdminMcpServer).filter(AdminMcpServer.server_id.in_(server_ids))
                servers.update({AdminMcpServer.icon: texts["icon"]}, synchronize_session=False)
                # Follow a market rename only where the installer kept the market name.
                servers.filter(AdminMcpServer.display_name == previous_name).update(
                    {AdminMcpServer.display_name: texts["display_name"]}, synchronize_session=False
                )
            updated = True
            continue
        tools = list(definition["tools"])
        version_id = f"mcpver_curated_{slug}"
        db.add(McpMarketItem(
            slug=slug,
            **texts,
            category=mcp_validation.validate_category(str(definition["category"])),
            tags=list(definition["tags"]),
            publisher_id=None,
            publisher_name=str(definition["publisher_name"]),
            source="admin",
            latest_version_id=version_id,
            status="active",
            status_reason=None,
            last_verified_at=None,
            created_at=now,
            updated_at=now,
        ))
        db.add(McpMarketVersion(
            version_id=version_id,
            slug=slug,
            version=mcp_validation.normalize_version(str(definition["version"])),
            transport=str(definition["transport"]),
            url=str(definition["url"]),
            auth_schema=schema,
            auth_config=auth_config,
            tools_json=tools,
            tool_hash=tool_snapshot_hash(tools),
            listing_notice=notice,
            source_server_id=None,
            approved_by="system-curated",
            approved_at=now,
            created_at=now,
        ))
        seeded.append(slug)
    if not seeded and not updated:
        return []
    db.commit()
    for slug in seeded:
        ml.set_listing_enabled(db, KIND_MCP, slug, True, updated_by="system-curated")
    return seeded
