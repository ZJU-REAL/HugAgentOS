from __future__ import annotations

from core.capabilities.constants import KIND_MCP
from tests.features.marketplace.mcp_marketplace_support import (
    AdminMcpServer,
    BadRequestError,
    McpMarketInstallation,
    McpMarketItem,
    McpMarketSubmission,
    McpMarketVersion,
    ResourceNotFoundError,
    _IS_CE_TREE,
    _admin_private_market,
    _approved_market,
    _install_market,
    _patch_install_side_effects,
    _patch_probe,
    _private_server,
    _tools,
    db,
    decrypt_mcp_headers,
    listing,
    management,
    materialize_mcp_http_connection,
    mcp_administration,
    mcp_curated,
    mcp_listing,
    mcp_revalidation,
    mcp_submissions,
    pytest,
    tool_snapshot_hash,
)

_ENDPOINT_AUTH = [{"key": "ENDPOINT", "label": "Endpoint", "target": "url", "required": True, "secret": True}]


def _seed_admin_approved(db):
    _private_server(db, owner=None)
    item, version = _approved_market(db)
    item.source = "admin"
    db.commit()
    return item, version


@pytest.mark.asyncio
async def test_curated_templates_seed_once_and_materialize_user_query_key(db, monkeypatch):
    assert set(mcp_curated.ensure_curated_market_items(db)) == {
        "amap-maps", "metaso-search", "github-official", "gitlab-official",
        "alibaba-cloud-observability", "notion-official", "alphaxiv", "huggingface-official",
        "linear-official", "atlassian-official", "sentry-official", "canva-official",
        "tencent-docs-official", "tencent-meeting-official", "wecom-doc", "getnote-official",
        "flomo-official", "zhihu-official", "bocha-search", "qcc-company",
        "oceanengine-official", "pixso-official", "modao-official", "mastergo-official",
        "kling-official", "ifind-stock", "alibaba-cloud-openapi", "baidu-ai-ocr",
    }
    assert mcp_curated.ensure_curated_market_items(db) == []
    gitlab_item = mcp_listing.get_market_item(db, "gitlab-official", owner_user_id="u2", viewer_user_id="u2")
    assert gitlab_item["auth_config"]["default_method"] == "oauth2"
    assert gitlab_item["supports_admin_credentials"] is False
    assert [method["type"] for method in gitlab_item["auth_config"]["methods"]] == ["oauth2"]

    actual_tools = _tools("maps_geo", "maps_weather")
    _patch_probe(monkeypatch, tools=actual_tools)
    installed = await _install_market("amap-maps", "u2", {"AMAP_API_KEY": "user-amap-key"})
    server = db.query(AdminMcpServer).filter_by(server_id=installed["server_id"]).one()
    assert server.url == "https://mcp.amap.com/mcp" and "user-amap-key" not in str(server.headers)
    runtime_url, runtime_headers = materialize_mcp_http_connection(server.url, decrypt_mcp_headers(server.headers))
    assert runtime_url == "https://mcp.amap.com/mcp?key=user-amap-key" and runtime_headers == {}
    assert server.tools_json == actual_tools and server.owner_user_id == "u2" and server.icon == "/home/brands/amap.png"


@pytest.mark.asyncio
async def test_curated_bearer_token_gets_prefix_and_can_be_rotated(db, monkeypatch):
    mcp_curated.ensure_curated_market_items(db)
    _patch_probe(monkeypatch, tools=_tools("metaso_web_search"))
    installed = await _install_market("metaso-search", "u2", {"METASO_API_KEY": "first-key"})
    server = db.query(AdminMcpServer).filter_by(server_id=installed["server_id"]).one()
    assert decrypt_mcp_headers(server.headers)["Authorization"] == "Bearer first-key"

    updated = await _install_market("metaso-search", "u2", {"METASO_API_KEY": "Bearer second-key"})
    db.refresh(server)
    assert updated["action"] == "existing"
    assert decrypt_mcp_headers(server.headers)["Authorization"] == "Bearer second-key"


@pytest.mark.asyncio
async def test_tool_drift_pauses_new_installation(db, monkeypatch):
    _approved_market(db)
    _patch_probe(monkeypatch, tools=_tools("search_documents", "delete_documents"))
    with pytest.raises(BadRequestError, match="发生变化"):
        await _install_market("acme-search", "u2", {"Authorization": "Bearer u2"})
    assert db.query(McpMarketItem).filter_by(slug="acme-search").one().status == "changed"
    assert db.query(McpMarketInstallation).count() == 0


@pytest.mark.asyncio
async def test_failed_update_probe_never_commits_plaintext_credentials(db, monkeypatch):
    _approved_market(db)
    _patch_probe(monkeypatch)
    installed = await _install_market("acme-search", "u2", {"Authorization": "Bearer original"})
    _patch_probe(monkeypatch, tools=_tools("changed_tool"))
    with pytest.raises(BadRequestError, match="发生变化"):
        await _install_market("acme-search", "u2", {"Authorization": "Bearer replacement"})
    server = db.query(AdminMcpServer).filter_by(server_id=installed["server_id"]).one()
    assert decrypt_mcp_headers(server.headers)["Authorization"] == "Bearer original"
    assert "original" not in str(server.headers) and "replacement" not in str(server.headers)


@pytest.mark.asyncio
async def test_security_suspension_disables_all_derived_servers(db, monkeypatch):
    _approved_market(db)
    _patch_probe(monkeypatch)
    await _install_market("acme-search", "u2", {"Authorization": "Bearer u2"})
    await _install_market("acme-search", "u3", {"Authorization": "Bearer u3"})
    result = mcp_administration.set_suspended(db, "acme-search", suspended=True, reason="malware")
    assert result["disabled_installations"] == 2
    assert all(not row.is_enabled for row in db.query(AdminMcpServer).all())
    assert {row.status for row in db.query(McpMarketInstallation).all()} == {"suspended"}

    restored = mcp_administration.set_suspended(db, "acme-search", suspended=False)
    assert restored["restored_installations"] == 2
    assert all(row.is_enabled for row in db.query(AdminMcpServer).all())
    assert {row.status for row in db.query(McpMarketInstallation).all()} == {"active"}


@pytest.mark.asyncio
async def test_review_rechecks_live_snapshot(db, monkeypatch):
    source = _private_server(db)
    _patch_probe(monkeypatch)
    submitted = await mcp_submissions.submit_to_marketplace(
        source.server_id, owner_user_id="u1", submitter_name="Alice", category="信息检索", version="1.0.0"
    )
    _patch_probe(monkeypatch, tools=_tools("changed_after_submission"))
    with pytest.raises(BadRequestError, match="重新提交"):
        await mcp_submissions.review_submission(submitted["submission_id"], approve=True, reviewed_by="admin")
    assert db.query(McpMarketSubmission).one().status == "pending"
    assert db.query(McpMarketItem).count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tools,expected_status,expected_reason",
    [
        (None, "active", ""),
        (_tools("changed_after_review"), "changed", "需发布新版本"),
    ],
    ids=["unchanged", "drifted"],
)
async def test_missing_source_revalidates_from_reviewed_version(db, monkeypatch, tools, expected_status, expected_reason):
    _approved_market(db)
    _patch_probe(monkeypatch, tools=tools)
    result = await mcp_revalidation.revalidate_market_item("acme-search")
    assert result["status"] == expected_status
    if expected_reason:
        assert expected_reason in result["status_reason"]
    else:
        assert result["status_reason"] == ""


@pytest.mark.asyncio
async def test_manual_admin_revalidation_accepts_drift_as_new_version(db, monkeypatch):
    item, old_version = _seed_admin_approved(db)
    changed_tools = _tools("search_documents", "list_accessible_projects")
    _patch_probe(monkeypatch, tools=changed_tools)
    result = await mcp_revalidation.revalidate_market_item("acme-search", accept_changes=True)
    assert result["status"] == "active" and result["snapshot_accepted"] is True
    assert result["previous_version"] == "1.0.0" and result["version"] == "1.0.1"
    versions = {row.version: row for row in db.query(McpMarketVersion).filter_by(slug="acme-search").all()}
    assert set(versions) == {"1.0.0", "1.0.1"}
    assert versions["1.0.0"].tool_hash == old_version.tool_hash
    assert versions["1.0.1"].tool_hash == tool_snapshot_hash(changed_tools)
    assert versions["1.0.1"].approved_by == "admin-revalidation"
    assert item.latest_version_id == versions["1.0.1"].version_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tools,accept_changes,reason_substr",
    [
        (_tools("changed_after_review"), False, None),
        ([], True, "未返回任何工具"),
    ],
    ids=["periodic_never_auto_accepts", "manual_rejects_empty_snapshot"],
)
async def test_revalidation_rejects_unaccepted_or_empty_drift(db, monkeypatch, tools, accept_changes, reason_substr):
    _seed_admin_approved(db)
    _patch_probe(monkeypatch, tools=tools)
    result = await mcp_revalidation.revalidate_market_item("acme-search", accept_changes=accept_changes)
    assert result["status"] == "changed"
    if reason_substr:
        assert reason_substr in result["status_reason"]
    assert db.query(McpMarketVersion).filter_by(slug="acme-search").count() == 1


def test_curated_rename_reaches_listing_and_untouched_installs(db):
    mcp_curated.ensure_curated_market_items(db)
    item = db.query(McpMarketItem).filter_by(slug="notion-official").one()
    item.display_name = "Notion MCP"
    for owner, server_id, name in (("u1", "srv_kept", "Notion MCP"), ("u2", "srv_renamed", "我的笔记")):
        db.add(AdminMcpServer(server_id=server_id, display_name=name, transport="streamable_http", url="https://mcp.notion.com/mcp"))
        db.add(McpMarketInstallation(
            install_id=f"inst_{server_id}", slug="notion-official", version_id=item.latest_version_id,
            server_id=server_id, owner_user_id=owner, installed_by=owner,
        ))
    db.commit()
    mcp_curated.ensure_curated_market_items(db)
    db.refresh(item)
    assert item.display_name == "Notion"
    assert {row.server_id: row.display_name for row in db.query(AdminMcpServer).all()} == {
        "srv_kept": "Notion", "srv_renamed": "我的笔记",
    }


@pytest.mark.asyncio
async def test_dns_failure_during_revalidation_keeps_listing_active(db, monkeypatch):
    mcp_curated.ensure_curated_market_items(db)

    async def unresolved(*_args, **_kwargs):
        raise management.McpHostResolutionError(message="MCP 服务域名解析失败：gaierror")

    monkeypatch.setattr(mcp_revalidation, "validate_remote_mcp_url", unresolved)
    result = await mcp_revalidation.revalidate_market_item("notion-official")
    assert result["status"] == "active" and "域名解析失败" in result["revalidation_error"]
    item = db.query(McpMarketItem).filter_by(slug="notion-official").one()
    db.refresh(item)
    assert item.status == "active"


@pytest.mark.skipif(_IS_CE_TREE, reason="CE marketplace listings are always public")
def test_mcp_visibility_uses_shared_marketplace_scope(db):
    item, _ = _approved_market(db)
    listing.set_listing_visibility(
        db, KIND_MCP, item.slug, visibility="scoped",
        grants=[{"principal_type": "user", "principal_id": "u2"}],
    )
    visible = mcp_listing.list_market_items(db, owner_user_id="u2", viewer_user_id="u2")
    hidden = mcp_listing.list_market_items(db, owner_user_id="u3", viewer_user_id="u3")
    assert [row["slug"] for row in visible["items"]] == ["acme-search"] and hidden["items"] == []


@pytest.mark.asyncio
async def test_delisted_item_blocks_user_install_but_not_admin_install(db, monkeypatch):
    item, _ = _approved_market(db)
    _patch_probe(monkeypatch)
    listing.set_listing_enabled(db, KIND_MCP, item.slug, False)
    with pytest.raises(ResourceNotFoundError):
        await _install_market(item.slug, "u2", {"Authorization": "Bearer u2"})
    installed = await _install_market(item.slug, None, {"Authorization": "Bearer global"}, installed_by="admin")
    assert installed["action"] == "installed"


@pytest.mark.asyncio
async def test_user_installs_admin_published_private_network_mcp(db, monkeypatch):
    _admin_private_market(db)
    _patch_install_side_effects(monkeypatch)
    installed = await _install_market("builtin-search", "u2")
    row = db.query(AdminMcpServer).filter(AdminMcpServer.owner_user_id == "u2").one()
    assert installed["server_id"] == row.server_id and row.url == "http://mcp:9102/mcp/"


@pytest.mark.asyncio
async def test_installer_cannot_redirect_an_admin_item_to_another_private_host(db, monkeypatch):
    _admin_private_market(db, auth_schema=_ENDPOINT_AUTH)
    _patch_install_side_effects(monkeypatch)
    with pytest.raises(BadRequestError, match="本机、内网或保留地址"):
        await _install_market("builtin-search", "u2", {"ENDPOINT": "http://127.0.0.1:9102/mcp/"})
    assert db.query(AdminMcpServer).count() == 0


@pytest.mark.asyncio
async def test_installer_may_keep_the_admin_host_when_overriding_the_endpoint(db, monkeypatch):
    _admin_private_market(db, auth_schema=_ENDPOINT_AUTH)
    _patch_install_side_effects(monkeypatch)
    await _install_market("builtin-search", "u2", {"ENDPOINT": "http://mcp:9102/mcp/tenant-a"})
    assert db.query(AdminMcpServer).filter(AdminMcpServer.owner_user_id == "u2").count() == 1
