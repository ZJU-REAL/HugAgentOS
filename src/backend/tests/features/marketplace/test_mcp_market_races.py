"""Administrator decisions made while a remote probe is running are kept."""

from __future__ import annotations

import pytest
from core.capabilities.constants import KIND_MCP
from core.foundation.db.models import AdminMcpServer
from core.foundation.infra.exceptions import ResourceNotFoundError
from features.marketplace import edition as listing
from features.marketplace import mcp_administration, mcp_installation, mcp_listing, mcp_revalidation
from features.marketplace.models import McpMarketInstallation
from tests.features.marketplace.mcp_marketplace_support import (  # noqa: F401 - fixture
    _approved_market,
    _install_market,
    _patch_probe,
    db,
)

_CREDENTIALS = {"Authorization": "Bearer user-secret"}


def _probe_that(monkeypatch, module, act):
    """The remote probe succeeds, after ``act`` ran in the meantime."""

    async def probe(_row, **_options):
        act()
        return True, ""

    monkeypatch.setattr(module, "probe_mcp_connectivity", probe)


def _suspend(db):
    return lambda: mcp_administration.set_suspended(
        db, "acme-search", suspended=True, reason="unsafe"
    )


@pytest.mark.asyncio
async def test_the_monitor_does_not_relist_an_item_suspended_during_its_probe(
    db, monkeypatch
):  # noqa: F811
    item, _ = _approved_market(db, source="admin")
    _patch_probe(monkeypatch)
    _probe_that(monkeypatch, mcp_revalidation, _suspend(db))
    await mcp_revalidation.revalidate_market_item("acme-search", keep_suspended=True)
    db.refresh(item)
    assert (item.status, item.status_reason) == ("suspended", "unsafe")


@pytest.mark.asyncio
async def test_an_administrator_can_still_restore_an_item_by_revalidating(
    db, monkeypatch
):  # noqa: F811
    item, _ = _approved_market(db, source="admin")
    _patch_probe(monkeypatch)
    _suspend(db)()
    await mcp_revalidation.revalidate_market_item("acme-search", accept_changes=True)
    db.refresh(item)
    assert item.status == "active"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["suspended", "unlisted"])
async def test_an_install_is_refused_when_the_item_is_withdrawn_during_its_probe(
    db, monkeypatch, change
):  # noqa: F811
    _approved_market(db)
    _patch_probe(monkeypatch)
    withdraw = (
        _suspend(db)
        if change == "suspended"
        else (lambda: listing.set_listing_enabled(db, KIND_MCP, "acme-search", False))
    )
    _probe_that(monkeypatch, mcp_installation, withdraw)
    with pytest.raises(ResourceNotFoundError):
        await _install_market("acme-search", "u2", _CREDENTIALS)
    assert db.query(McpMarketInstallation).count() == db.query(AdminMcpServer).count() == 0


def test_listing_many_items_does_not_query_each_of_them(db):  # noqa: F811
    from features.marketplace import mcp_curated
    from sqlalchemy import event

    mcp_curated.ensure_curated_market_items(db)
    statements = []
    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    mcp_curated.ensure_curated_market_items(db)
    items = mcp_listing.list_market_items(db, owner_user_id="u1", viewer_user_id="u1")["items"]
    assert len(items) > 20 and len(statements) < 20
