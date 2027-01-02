"""Reviewed MCP marketplace lifecycle: submission, publishing, installation, revalidation."""

from __future__ import annotations

import json
import socket

import pytest
from api.routes.v1 import admin_mcp_servers as admin_mcp_routes
from core.capabilities.constants import KIND_MCP
from core.capabilities.mcp import network
from core.capabilities.mcp.connection import decrypt_mcp_headers, materialize_mcp_http_connection
from core.capabilities.mcp.tool_metadata import tool_snapshot_hash
from core.foundation.db.models import AdminMcpServer
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from features.marketplace import edition as listing
from features.marketplace import (
    mcp_administration,
    mcp_curated,
    mcp_listing,
    mcp_publishing,
    mcp_revalidation,
    mcp_submissions,
)
from features.marketplace.api.catalog_ownership import _load_owned_capability_items
from features.marketplace.models import (
    McpMarketInstallation,
    McpMarketItem,
    McpMarketSubmission,
    McpMarketVersion,
)
from tests.features.marketplace.mcp_marketplace_support import (  # noqa: F401 - fixture
    _IS_CE_TREE,
    _approved_market,
    _install_market,
    _patch_probe,
    _private_server,
    _tools,
    db,
    submit_server,
)


async def _publish_admin_source(
    db,
    monkeypatch,
    server_id: str,
    *,
    url: str = "https://mcp.example.test/mcp",
    link_as_installation: bool = False,
):
    source = _private_server(db, owner=None, server_id=server_id, url=url)
    _patch_probe(monkeypatch)
    published = await mcp_publishing.publish_admin_server(
        source.server_id,
        mcp_publishing.Publication(
            category="信息检索",
            version="1.0.0",
            link_as_installation=link_as_installation,
        ),
    )
    return source, published


@pytest.mark.asyncio
async def test_submit_snapshots_without_credentials_then_approve(db, monkeypatch):
    source = _private_server(db)
    _patch_probe(monkeypatch)
    result = await submit_server(source)
    submission = (
        db.query(McpMarketSubmission).filter_by(submission_id=result["submission_id"]).one()
    )
    assert submission.status == "pending"
    assert submission.auth_schema == [
        {
            "key": "Authorization",
            "label": "Authorization",
            "target": "header",
            "required": True,
            "secret": True,
        }
    ]
    assert "publisher-secret" not in str(submission.auth_schema)
    assert submission.tools_json == _tools("search_documents")

    reviewed = await mcp_submissions.review_submission(
        submission.submission_id, approve=True, reviewed_by="admin"
    )
    assert reviewed["status"] == "approved"
    item = db.query(McpMarketItem).filter_by(slug=submission.slug).one()
    version = db.query(McpMarketVersion).filter_by(version_id=item.latest_version_id).one()
    assert item.source == "community" and version.tool_hash == tool_snapshot_hash(
        _tools("search_documents")
    )


@pytest.mark.asyncio
async def test_market_installed_private_server_cannot_submit_again(db):
    item, version = _approved_market(db)
    source = _private_server(db)
    db.add(
        McpMarketInstallation(
            install_id="mcpins_no_resubmit",
            slug=item.slug,
            version_id=version.version_id,
            server_id=source.server_id,
            owner_user_id="u1",
            status="active",
        )
    )
    db.commit()
    _, mcps = _load_owned_capability_items(db, "u1")
    assert (
        next(row for row in mcps if row["id"] == source.server_id)["marketplace_installed"] is True
    )
    with pytest.raises(BadRequestError, match="不能再次申请上架"):
        await submit_server(source)


@pytest.mark.asyncio
async def test_submission_strips_query_secret_into_install_schema(db, monkeypatch):
    source = _private_server(
        db, url="https://mcp.example.test/mcp?key=publisher-secret&locale=zh-CN"
    )
    _patch_probe(monkeypatch)
    submitted = await submit_server(source)
    row = db.query(McpMarketSubmission).filter_by(submission_id=submitted["submission_id"]).one()
    assert row.url == "https://mcp.example.test/mcp?locale=zh-CN"
    assert row.auth_schema[-1] == {
        "key": "QUERY_KEY",
        "label": "key",
        "target": "query",
        "name": "key",
        "required": True,
        "secret": True,
    }
    assert "publisher-secret" not in str(row.url) and "publisher-secret" not in str(row.auth_schema)


@pytest.mark.asyncio
async def test_marketplace_first_admin_source_is_reused_on_global_install(db, monkeypatch):
    source, published = await _publish_admin_source(db, monkeypatch, "market_source")
    db.refresh(source)
    assert published["installed"] is False and source.is_enabled is False
    assert source.extra_config["market_source_only"] is True
    assert db.query(McpMarketInstallation).count() == 0
    assert published["requires_auth"] is True and published["credentials_managed_by_admin"] is True
    assert published["requires_user_credentials"] is False
    assert "publisher-secret" not in json.dumps(published)

    installed = await _install_market(published["slug"], owner=None, installed_by="admin")
    db.refresh(source)
    assert installed["server_id"] == source.server_id and source.is_enabled is True
    assert "market_source_only" not in source.extra_config
    assert decrypt_mcp_headers(source.headers)["Authorization"] == "Bearer publisher-secret"
    assert db.query(AdminMcpServer).count() == 1
    assert db.query(McpMarketInstallation).one().server_id == source.server_id


@pytest.mark.asyncio
async def test_user_install_reuses_admin_managed_credentials_without_exposing_them(db, monkeypatch):
    source, published = await _publish_admin_source(db, monkeypatch, "shared_market_source")
    listed = mcp_listing.get_market_item(
        db, published["slug"], owner_user_id="u2", viewer_user_id="u2"
    )
    assert (
        listed["credentials_managed_by_admin"] is True
        and listed["requires_user_credentials"] is False
    )
    assert "publisher-secret" not in json.dumps(listed)

    installed = await _install_market(published["slug"], "u2")
    private_server = db.query(AdminMcpServer).filter_by(server_id=installed["server_id"]).one()
    assert private_server.owner_user_id == "u2"
    assert decrypt_mcp_headers(private_server.headers)["Authorization"] == "Bearer publisher-secret"
    assert "publisher-secret" not in str(private_server.headers)
    db.refresh(source)
    assert source.is_enabled is False and source.extra_config["market_source_only"] is True


@pytest.mark.asyncio
async def test_market_edit_can_require_installer_credentials_without_reusing_source(
    db, monkeypatch
):
    source, published = await _publish_admin_source(db, monkeypatch, "installer_auth_source")
    updated = mcp_administration.update_market_item(
        db, published["slug"], requires_auth=True, credential_mode="installer"
    )
    assert updated["requires_auth"] is True and updated["credentials_managed_by_admin"] is False
    assert (
        updated["requires_user_credentials"] is True
        and updated["auth_config"]["credential_mode"] == "installer"
    )
    assert decrypt_mcp_headers(source.headers)["Authorization"] == "Bearer publisher-secret"
    with pytest.raises(BadRequestError, match="请填写安装凭据"):
        await _install_market(published["slug"], "u2")


@pytest.mark.asyncio
async def test_market_edit_sets_admin_token_and_keeps_it_out_of_responses(db, monkeypatch):
    source, published = await _publish_admin_source(db, monkeypatch, "edited_admin_auth_source")
    updated = mcp_administration.update_market_item(
        db,
        published["slug"],
        requires_auth=True,
        credential_mode="admin",
        managed_credentials={"Authorization": "Bearer centrally-managed"},
    )
    assert (
        updated["credentials_managed_by_admin"] is True
        and updated["requires_user_credentials"] is False
    )
    assert updated["auth_config"]["credential_mode"] == "admin"
    assert "centrally-managed" not in json.dumps(updated)
    db.refresh(source)
    assert decrypt_mcp_headers(source.headers)["Authorization"] == "Bearer centrally-managed"
    assert "centrally-managed" not in str(source.headers)

    installed = await _install_market(published["slug"], "u2")
    private_server = db.query(AdminMcpServer).filter_by(server_id=installed["server_id"]).one()
    assert (
        decrypt_mcp_headers(private_server.headers)["Authorization"] == "Bearer centrally-managed"
    )


@pytest.mark.asyncio
async def test_admin_token_given_at_creation_serves_users_without_being_shown(db, monkeypatch):
    _patch_probe(monkeypatch, tools=_tools("search_documents"))
    monkeypatch.setattr(
        admin_mcp_routes, "_probe_connectivity", mcp_publishing.probe_mcp_connectivity
    )
    monkeypatch.setattr(admin_mcp_routes, "_refresh_caches", lambda: None)
    await admin_mcp_routes.create_mcp_server(
        admin_mcp_routes.McpServerCreateRequest(
            server_id="admin_token_mcp",
            display_name="Admin Token MCP",
            description="Uses one administrator token",
            transport="streamable_http",
            url="https://mcp.example.test/mcp",
            publish_to_marketplace=True,
            market_requires_auth=True,
            market_auth_type="token",
            market_auth_header="Authorization",
            market_auth_prefix="Bearer ",
            market_admin_token="central-secret",
        )
    )
    source = db.query(AdminMcpServer).filter_by(server_id="admin_token_mcp").one()
    assert decrypt_mcp_headers(source.headers)["Authorization"] == "Bearer central-secret"
    assert "central-secret" not in str(source.headers)
    listed = mcp_listing.list_market_items(db, owner_user_id="u2", viewer_user_id="u2")["items"][0]
    assert (
        listed["credentials_managed_by_admin"] is True
        and listed["requires_user_credentials"] is False
    )
    assert "central-secret" not in json.dumps(listed)


@pytest.mark.asyncio
async def test_move_existing_published_server_removes_global_installation(db, monkeypatch):
    source, _ = await _publish_admin_source(
        db, monkeypatch, "published_global", link_as_installation=True
    )
    assert db.query(McpMarketInstallation).count() == 1
    moved = await mcp_publishing.publish_admin_server(
        source.server_id,
        mcp_publishing.Publication(
            category="信息检索", version="1.0.1", link_as_installation=False
        ),
    )
    db.refresh(source)
    assert moved["installed"] is False and source.is_enabled is False
    assert source.extra_config["market_source_only"] is True
    assert db.query(McpMarketInstallation).count() == 0


@pytest.mark.asyncio
async def test_install_uses_installers_own_encrypted_credentials(db, monkeypatch):
    _approved_market(db)
    _patch_probe(monkeypatch)
    first = await _install_market("acme-search", "u2", {"Authorization": "Bearer user-two"})
    second = await _install_market("acme-search", "u3", {"Authorization": "Bearer user-three"})
    first_server = db.query(AdminMcpServer).filter_by(server_id=first["server_id"]).one()
    second_server = db.query(AdminMcpServer).filter_by(server_id=second["server_id"]).one()
    assert first_server.owner_user_id == "u2" and second_server.owner_user_id == "u3"
    assert decrypt_mcp_headers(first_server.headers)["Authorization"] == "Bearer user-two"
    assert decrypt_mcp_headers(second_server.headers)["Authorization"] == "Bearer user-three"
    assert first_server.headers != second_server.headers
    assert db.query(McpMarketInstallation).count() == 2

    # Renaming the listing reaches installed copies and leaves their credentials alone.
    edited = mcp_administration.update_market_item(
        db,
        "acme-search",
        display_name="Acme Knowledge",
        description="Updated",
        user_intro="## 用途",
        category="通用工具",
        tags=["search", "knowledge", "search"],
        icon="/home/mcp/knowledge.svg",
    )
    assert edited["updated_installations"] == 2 and edited["tags"] == ["search", "knowledge"]
    db.refresh(first_server)
    assert (first_server.display_name, first_server.description) == ("Acme Knowledge", "Updated")
    assert decrypt_mcp_headers(first_server.headers)["Authorization"] == "Bearer user-two"


def _patch_install_side_effects(monkeypatch):
    """Keep the real URL guard in play while stubbing the network around it."""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.27.0.4", 9102))],
    )
    _patch_probe(monkeypatch, skip_validate=True)


_ENDPOINT_AUTH = [
    {"key": "ENDPOINT", "label": "Endpoint", "target": "url", "required": True, "secret": True}
]


def _seed_admin_approved(db):
    _private_server(db, owner=None)
    return _approved_market(db, source="admin")


@pytest.mark.asyncio
async def test_curated_templates_seed_once_and_materialize_user_query_key(db, monkeypatch):
    assert {"amap-maps", "gitlab-official"} <= set(mcp_curated.ensure_curated_market_items(db))
    assert mcp_curated.ensure_curated_market_items(db) == []
    gitlab_item = mcp_listing.get_market_item(
        db, "gitlab-official", owner_user_id="u2", viewer_user_id="u2"
    )
    assert gitlab_item["auth_config"]["default_method"] == "oauth2"
    assert gitlab_item["supports_admin_credentials"] is False
    assert [method["type"] for method in gitlab_item["auth_config"]["methods"]] == ["oauth2"]

    actual_tools = _tools("maps_geo", "maps_weather")
    _patch_probe(monkeypatch, tools=actual_tools)
    installed = await _install_market("amap-maps", "u2", {"AMAP_API_KEY": "user-amap-key"})
    server = db.query(AdminMcpServer).filter_by(server_id=installed["server_id"]).one()
    assert server.url == "https://mcp.amap.com/mcp" and "user-amap-key" not in str(server.headers)
    runtime_url, runtime_headers = materialize_mcp_http_connection(
        server.url, decrypt_mcp_headers(server.headers)
    )
    assert runtime_url == "https://mcp.amap.com/mcp?key=user-amap-key" and runtime_headers == {}
    assert (
        server.tools_json == actual_tools
        and server.owner_user_id == "u2"
        and server.icon == "/home/brands/amap.png"
    )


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
    submitted = await submit_server(source)
    _patch_probe(monkeypatch, tools=_tools("changed_after_submission"))
    with pytest.raises(BadRequestError, match="重新提交"):
        await mcp_submissions.review_submission(
            submitted["submission_id"], approve=True, reviewed_by="admin"
        )
    assert db.query(McpMarketSubmission).one().status == "pending"
    assert db.query(McpMarketItem).count() == 0


@pytest.mark.asyncio
async def test_manual_admin_revalidation_accepts_drift_as_new_version(db, monkeypatch):
    item, old_version = _seed_admin_approved(db)
    changed_tools = _tools("search_documents", "list_accessible_projects")
    _patch_probe(monkeypatch, tools=changed_tools)
    result = await mcp_revalidation.revalidate_market_item("acme-search", accept_changes=True)
    assert result["status"] == "active" and result["snapshot_accepted"] is True
    assert result["previous_version"] == "1.0.0" and result["version"] == "1.0.1"
    versions = {
        row.version: row for row in db.query(McpMarketVersion).filter_by(slug="acme-search").all()
    }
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
async def test_revalidation_rejects_unaccepted_or_empty_drift(
    db, monkeypatch, tools, accept_changes, reason_substr
):
    _seed_admin_approved(db)
    _patch_probe(monkeypatch, tools=tools)
    result = await mcp_revalidation.revalidate_market_item(
        "acme-search", accept_changes=accept_changes
    )
    assert result["status"] == "changed"
    if reason_substr:
        assert reason_substr in result["status_reason"]
    assert db.query(McpMarketVersion).filter_by(slug="acme-search").count() == 1


def test_curated_rename_reaches_listing_and_untouched_installs(db):
    mcp_curated.ensure_curated_market_items(db)
    item = db.query(McpMarketItem).filter_by(slug="notion-official").one()
    item.display_name = "Notion MCP"
    for owner, server_id, name in (
        ("u1", "srv_kept", "Notion MCP"),
        ("u2", "srv_renamed", "我的笔记"),
    ):
        db.add(
            AdminMcpServer(
                server_id=server_id,
                display_name=name,
                transport="streamable_http",
                url="https://mcp.notion.com/mcp",
            )
        )
        db.add(
            McpMarketInstallation(
                install_id=f"inst_{server_id}",
                slug="notion-official",
                version_id=item.latest_version_id,
                server_id=server_id,
                owner_user_id=owner,
                installed_by=owner,
            )
        )
    db.commit()
    mcp_curated.ensure_curated_market_items(db)
    db.refresh(item)
    assert item.display_name == "Notion"
    assert {row.server_id: row.display_name for row in db.query(AdminMcpServer).all()} == {
        "srv_kept": "Notion",
        "srv_renamed": "我的笔记",
    }


@pytest.mark.asyncio
async def test_dns_failure_during_revalidation_keeps_listing_active(db, monkeypatch):
    mcp_curated.ensure_curated_market_items(db)

    async def unresolved(*_args, **_kwargs):
        raise network.McpHostResolutionError(message="MCP 服务域名解析失败：gaierror")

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
        db,
        KIND_MCP,
        item.slug,
        visibility="scoped",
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
    installed = await _install_market(
        item.slug, None, {"Authorization": "Bearer global"}, installed_by="admin"
    )
    assert installed["action"] == "installed"


@pytest.mark.asyncio
async def test_installer_cannot_redirect_an_admin_item_to_another_private_host(db, monkeypatch):
    """The admin's own intranet host is allowed; any other private host is not."""
    _approved_market(db, source="admin", url="http://mcp:9102/mcp/", auth_schema=_ENDPOINT_AUTH)
    _patch_install_side_effects(monkeypatch)
    with pytest.raises(BadRequestError, match="本机、内网或保留地址"):
        await _install_market("acme-search", "u2", {"ENDPOINT": "http://127.0.0.1:9102/mcp/"})
    assert db.query(AdminMcpServer).count() == 0
    await _install_market("acme-search", "u2", {"ENDPOINT": "http://mcp:9102/mcp/tenant-a"})
    assert db.query(AdminMcpServer).filter(AdminMcpServer.owner_user_id == "u2").count() == 1
