"""Organization connectors appear in the user MCP market; installing one lifts the admin-off lock for that user."""
from __future__ import annotations

import pytest

from core.capabilities.catalog.overrides import CatalogService
from core.capabilities.constants import OVERRIDE_MARKET_INSTALLED
from core.capabilities.catalog.resolver import _merge_kind
from core.db.models import AdminMcpServer
from core.infra.exceptions import ResourceNotFoundError
from features.marketplace import mcp_org, mcp_listing
from features.marketplace.models import McpMarketInstallation
from tests.features.marketplace.mcp_marketplace_support import (
    _tools,
    db,  # noqa: F401 - fixture
)


def _org(db, server_id: str, *, enabled: bool, **extra):
    db.add(AdminMcpServer(
        server_id=server_id, display_name=server_id, description="", transport="streamable_http",
        url="https://mcp.example.test/mcp", tools_json=_tools("search"), is_enabled=enabled, **extra,
    ))
    db.commit()


def _listed(db, user="u1"):
    items = mcp_listing.list_market_items(db, owner_user_id=user, viewer_user_id=user, include_org=True)["items"]
    return {item["slug"]: item for item in items}


def _runtime_enabled(db, user="u1"):
    base = [{"id": row.server_id, "enabled": row.is_enabled} for row in db.query(AdminMcpServer).all()]
    return _merge_kind(base, CatalogService(db).get_user_overrides(user, "mcp")["mcps"], market_unlock=True)


def test_disabled_org_connector_is_installable_from_market(db):
    _org(db, "internet_search", enabled=False)
    _org(db, "web_fetch", enabled=True)

    listed = _listed(db)
    assert listed["server:internet_search"]["system_provided"] is False
    assert listed["server:web_fetch"]["system_provided"] is True
    assert "internet_search" not in _runtime_enabled(db)

    mcp_org.install_org_item(db, "server:internet_search", "u1")

    assert _listed(db)["server:internet_search"]["system_provided"] is True
    assert "internet_search" in _runtime_enabled(db)
    # Only the installing user gets it.
    assert _listed(db, "u2")["server:internet_search"]["system_provided"] is False
    assert "internet_search" not in _runtime_enabled(db, "u2")


def test_plain_toggle_does_not_bring_back_an_admin_disabled_connector(db):
    _org(db, "internet_search", enabled=False)
    CatalogService(db).update_override(user_id="u1", kind="mcp", item_id="internet_search", enabled=True)

    assert "internet_search" not in _runtime_enabled(db)
    assert _listed(db)["server:internet_search"]["system_provided"] is False


def test_market_install_mark_only_unlocks_connectors(db):
    _org(db, "internet_search", enabled=False)
    mcp_org.install_org_item(db, "server:internet_search", "u1")
    base = [{"id": "internet_search", "enabled": False}]
    overrides = CatalogService(db).get_user_overrides("u1", "mcp")["mcps"]

    assert _merge_kind(base, overrides) == []


def test_turning_it_off_uninstalls(db):
    _org(db, "internet_search", enabled=False)
    mcp_org.install_org_item(db, "server:internet_search", "u1")
    CatalogService(db).update_override(user_id="u1", kind="mcp", item_id="internet_search", enabled=False)

    assert CatalogService(db).get_user_overrides("u1", "mcp")["mcps"][0]["config"][OVERRIDE_MARKET_INSTALLED]
    assert "internet_search" not in _runtime_enabled(db)
    assert _listed(db)["server:internet_search"]["system_provided"] is False


def test_only_plain_org_connectors_are_listed(db):
    _org(db, "mmcp_system_copy", enabled=False)
    db.add(McpMarketInstallation(install_id="i1", slug="acme", version_id="v1", server_id="mmcp_system_copy",
                                 owner_user_id=None, status="active", installed_by="admin"))
    _org(db, "db_sales", enabled=True, extra_config={"managed_by": "datasources"})
    _org(db, "umcp_private", enabled=True, owner_user_id="u1")

    slugs = set(_listed(db))
    assert not {"server:mmcp_system_copy", "server:db_sales", "server:umcp_private"} & slugs
    with pytest.raises(ResourceNotFoundError):
        mcp_org.install_org_item(db, "server:umcp_private", "u1")
