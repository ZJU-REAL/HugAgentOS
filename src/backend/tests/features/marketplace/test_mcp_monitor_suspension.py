"""What the periodic check may suspend and restore, and what stays with the administrator."""

from __future__ import annotations

import pytest
from core.foundation.db.models import AdminMcpServer
from core.foundation.infra.exceptions import BadRequestError
from core.foundation.infra.time import utc_now
from features.marketplace import (
    mcp_administration, mcp_catalog, mcp_curated, mcp_monitor, mcp_revalidation, mcp_submissions,
)
from features.marketplace.models import McpMarketItem, McpMarketSubmission, McpMarketVersion
from sqlalchemy.exc import IntegrityError
from tests.features.marketplace.mcp_marketplace_support import (  # noqa: F401 - fixture
    _approved_market, _install_market, _patch_probe, _private_server, db, submit_server,
)

OFFICIAL = "notion-official"


def _address(monkeypatch, *, safe: bool):
    async def validate(*_a, **_k):
        if not safe:
            raise BadRequestError(message="MCP 服务域名公共 DNS 安全复核失败")

    monkeypatch.setattr(mcp_revalidation, "validate_remote_mcp_url", validate)
    monkeypatch.setattr(mcp_revalidation, "refresh_mcp_caches", lambda: None)
    monkeypatch.setattr(mcp_administration, "refresh_mcp_caches", lambda: None)


async def _rounds(db, slug, count, failures=None):
    failures = {} if failures is None else failures
    for _ in range(count):
        if slug in mcp_monitor._monitored_slugs(db):
            await mcp_monitor._check(slug, failures)
        db.expire_all()
    return db.get(McpMarketItem, slug)


@pytest.mark.asyncio
async def test_one_failed_check_does_not_take_an_official_connector_away(db, monkeypatch):  # noqa: F811
    mcp_curated.ensure_curated_market_items(db)
    _address(monkeypatch, safe=False)
    failures = {}
    assert (await _rounds(db, OFFICIAL, 2, failures)).status == "active"
    _address(monkeypatch, safe=True)
    assert (await _rounds(db, OFFICIAL, 1, failures)).status == "active" and failures == {}
    _address(monkeypatch, safe=False)
    assert (await _rounds(db, OFFICIAL, 3)).status == "suspended"


@pytest.mark.asyncio
async def test_a_connector_the_check_suspended_returns_when_it_passes(db, monkeypatch):  # noqa: F811
    """线上 28 个官方连接器里 25 个就停在这个状态，原因文字与这里相同。"""
    mcp_curated.ensure_curated_market_items(db)
    item = db.get(McpMarketItem, OFFICIAL)
    item.status, item.status_reason = "suspended", "官方端点安全复检失败：MCP 服务域名公共 DNS 安全复核失败"
    db.commit()
    _address(monkeypatch, safe=True)
    item = await _rounds(db, OFFICIAL, 1)
    assert (item.status, item.status_reason) == ("active", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["管理员安全封禁", ""])
async def test_what_an_administrator_suspended_stays_suspended(db, monkeypatch, reason):  # noqa: F811
    mcp_curated.ensure_curated_market_items(db)
    _address(monkeypatch, safe=True)
    mcp_administration.set_suspended(db, OFFICIAL, suspended=True, reason=reason)
    assert (await _rounds(db, OFFICIAL, 2)).status == "suspended"
    assert (await mcp_revalidation.revalidate_market_item(OFFICIAL, keep_suspended=True))["status"] == "suspended"


@pytest.mark.asyncio
async def test_installations_follow_the_check_and_keep_what_their_owner_chose(db, monkeypatch):  # noqa: F811
    _approved_market(db, source="admin")
    _patch_probe(monkeypatch)
    installed = {
        owner: (await _install_market("acme-search", owner, {"Authorization": "Bearer x"}))["server_id"]
        for owner in ("u2", "u3")
    }
    db.get(AdminMcpServer, installed["u3"]).is_enabled = False  # u3 had switched it off
    db.commit()

    def enabled():
        db.expire_all()
        return {owner: db.get(AdminMcpServer, server_id).is_enabled for owner, server_id in installed.items()}

    _address(monkeypatch, safe=False)
    assert (await _rounds(db, "acme-search", 3)).status == "suspended"
    assert enabled() == {"u2": False, "u3": False}
    _address(monkeypatch, safe=True)
    assert (await _rounds(db, "acme-search", 1)).status == "active"
    assert enabled() == {"u2": True, "u3": False}
    assert all("off_before_suspension" not in (server.extra_config or {}) for server in db.query(AdminMcpServer))


@pytest.mark.asyncio
async def test_the_monitor_leaves_installations_an_earlier_release_suspended_to_their_owner(db, monkeypatch):  # noqa: F811
    _approved_market(db, source="admin")
    _patch_probe(monkeypatch)
    server_id = (await _install_market("acme-search", "u2", {"Authorization": "Bearer x"}))["server_id"]
    _address(monkeypatch, safe=False)
    await _rounds(db, "acme-search", 3)
    server = db.get(AdminMcpServer, server_id)
    server.extra_config = {k: v for k, v in server.extra_config.items() if k != "off_before_suspension"}
    db.commit()
    _address(monkeypatch, safe=True)
    assert (await _rounds(db, "acme-search", 1)).status == "active"
    db.expire_all()
    assert db.get(AdminMcpServer, server_id).is_enabled is False


@pytest.mark.asyncio
async def test_a_check_that_finds_nothing_new_does_not_reorder_the_market(db, monkeypatch):  # noqa: F811
    mcp_curated.ensure_curated_market_items(db)
    _address(monkeypatch, safe=True)
    before = db.get(McpMarketItem, OFFICIAL).updated_at
    item = await _rounds(db, OFFICIAL, 1)
    assert item.updated_at == before and item.last_verified_at is not None


def test_an_administrators_edit_of_an_official_connector_survives(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mcp_administration, "refresh_mcp_caches", lambda: None)
    mcp_curated.ensure_curated_market_items(db)
    definition = next(d for d in mcp_catalog.CURATED_MCP_MARKET_ITEMS if d["slug"] == OFFICIAL)
    mcp_administration.update_market_item(
        db, OFFICIAL, display_name="我们的 Notion", description=definition["description"])
    monkeypatch.setitem(definition, "description", "代码里的新简介")
    mcp_curated.ensure_curated_market_items(db)
    db.expire_all()
    item = db.get(McpMarketItem, OFFICIAL)
    # 改过的保留；没改过的继续跟着代码走
    assert (item.display_name, item.description) == ("我们的 Notion", "代码里的新简介")
    mcp_administration.update_market_item(db, OFFICIAL, display_name=definition["display_name"])
    assert "admin_fields" not in db.get(McpMarketVersion, item.latest_version_id).listing_notice


def test_reading_the_market_never_writes(db):  # noqa: F811
    from pathlib import Path

    from features.marketplace import api

    for source in Path(api.__file__).parent.glob("*mcp_marketplace.py"):
        assert "ensure_curated" not in source.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_second_click_does_not_file_a_second_application(db, monkeypatch):  # noqa: F811
    source = _private_server(db)
    _patch_probe(monkeypatch)
    probe = mcp_submissions.probe_mcp_connectivity
    clicks = []

    async def slow_probe(row, **options):
        if not clicks:
            clicks.append(await _submit_again(source))
        return await probe(row, **options)

    async def _submit_again(server):
        clicks.append("second")
        return await submit_server(server)

    monkeypatch.setattr(mcp_submissions, "probe_mcp_connectivity", slow_probe)
    with pytest.raises(BadRequestError, match="已有待审核"):
        await submit_server(source)
    row = db.query(McpMarketSubmission).one()
    fields = {c.name: getattr(row, c.name) for c in McpMarketSubmission.__table__.columns}
    db.add(McpMarketSubmission(**{**fields, "submission_id": "copy"}))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.add(McpMarketSubmission(**{**fields, "submission_id": "old", "status": "withdrawn", "deleted_at": utc_now()}))
    db.commit()
