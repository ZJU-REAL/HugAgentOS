from __future__ import annotations

from tests.features.marketplace.mcp_marketplace_support import (
    AdminMcpServer,
    BadRequestError,
    McpMarketInstallation,
    McpMarketVersion,
    _approved_market,
    _install_market,
    _patch_cache_refresh,
    _patch_probe,
    _publish_admin_source,
    _tools,
    admin_mcp_routes,
    db,
    decrypt_mcp_headers,
    json,
    mcp_administration,
    mcp_listing,
    mcp_publishing,
    pytest,
)


async def _fail_probe(*args, **kwargs):
    return False, "401 Unauthorized"


@pytest.mark.asyncio
async def test_removed_admin_credential_falls_back_to_installer_input(db, monkeypatch):
    source, published = await _publish_admin_source(db, monkeypatch, "unmanaged_market_source")
    source.headers = {}
    db.commit()
    listed = mcp_listing.get_market_item(db, published["slug"], owner_user_id="u2", viewer_user_id="u2")
    assert listed["credentials_managed_by_admin"] is False and listed["requires_user_credentials"] is True
    with pytest.raises(BadRequestError, match="请填写安装凭据"):
        await _install_market(published["slug"], "u2")


@pytest.mark.asyncio
async def test_market_edit_can_require_installer_credentials_without_reusing_source(db, monkeypatch):
    source, published = await _publish_admin_source(db, monkeypatch, "installer_auth_source")
    updated = mcp_administration.update_market_item(
        db, published["slug"], requires_auth=True, credential_mode="installer"
    )
    assert updated["requires_auth"] is True and updated["credentials_managed_by_admin"] is False
    assert updated["requires_user_credentials"] is True and updated["auth_config"]["credential_mode"] == "installer"
    assert decrypt_mcp_headers(source.headers)["Authorization"] == "Bearer publisher-secret"
    with pytest.raises(BadRequestError, match="请填写安装凭据"):
        await _install_market(published["slug"], "u2")


@pytest.mark.asyncio
async def test_market_edit_sets_admin_token_and_keeps_it_out_of_responses(db, monkeypatch):
    source, published = await _publish_admin_source(db, monkeypatch, "edited_admin_auth_source")
    updated = mcp_administration.update_market_item(
        db, published["slug"], requires_auth=True, credential_mode="admin",
        managed_credentials={"Authorization": "Bearer centrally-managed"},
    )
    assert updated["credentials_managed_by_admin"] is True and updated["requires_user_credentials"] is False
    assert updated["auth_config"]["credential_mode"] == "admin"
    assert "centrally-managed" not in json.dumps(updated)
    db.refresh(source)
    assert decrypt_mcp_headers(source.headers)["Authorization"] == "Bearer centrally-managed"
    assert "centrally-managed" not in str(source.headers)

    installed = await _install_market(published["slug"], "u2")
    private_server = db.query(AdminMcpServer).filter_by(server_id=installed["server_id"]).one()
    assert decrypt_mcp_headers(private_server.headers)["Authorization"] == "Bearer centrally-managed"


@pytest.mark.asyncio
async def test_create_market_mcp_with_blank_token_requires_each_installer(db, monkeypatch):
    _patch_probe(monkeypatch, probe_fn=_fail_probe, include_admin_routes=True)
    await admin_mcp_routes.create_mcp_server(
        admin_mcp_routes.McpServerCreateRequest(
            server_id="blank_token_mcp", display_name="Blank Token MCP",
            description="Discovers tools after the user authenticates", transport="streamable_http",
            url="https://mcp.example.test/mcp", publish_to_marketplace=True, market_requires_auth=True,
            market_auth_type="token", market_auth_header="Authorization", market_auth_prefix="Bearer ",
            market_admin_token="",
        )
    )
    listed = mcp_listing.list_market_items(db, owner_user_id="u2", viewer_user_id="u2")["items"][0]
    assert listed["requires_auth"] is True and listed["requires_user_credentials"] is True
    assert listed["credentials_managed_by_admin"] is False and listed["supports_admin_credentials"] is True
    assert listed["auth_config"]["credential_mode"] == "installer"
    assert listed["listing_notice"]["discovery_mode"] == "per_install" and listed["tool_count"] == 0

    async def _authenticated_probe(row, **_options):
        assert decrypt_mcp_headers(row.headers)["Authorization"] == "Bearer user-secret"
        row.tools_json = _tools("search_documents")
        return True, ""

    _patch_probe(monkeypatch, probe_fn=_authenticated_probe, skip_validate=True)
    installed = await _install_market(listed["slug"], "u2", {"Authorization": "user-secret"})
    private_server = db.query(AdminMcpServer).filter_by(server_id=installed["server_id"]).one()
    assert decrypt_mcp_headers(private_server.headers)["Authorization"] == "Bearer user-secret"
    assert private_server.tools_json == _tools("search_documents")


@pytest.mark.asyncio
async def test_create_market_mcp_with_admin_token_makes_user_install_tokenless(db, monkeypatch):
    _patch_probe(monkeypatch, tools=_tools("search_documents"), include_admin_routes=True)
    await admin_mcp_routes.create_mcp_server(
        admin_mcp_routes.McpServerCreateRequest(
            server_id="admin_token_mcp", display_name="Admin Token MCP",
            description="Uses one administrator token", transport="streamable_http",
            url="https://mcp.example.test/mcp", publish_to_marketplace=True, market_requires_auth=True,
            market_auth_type="token", market_auth_header="Authorization", market_auth_prefix="Bearer ",
            market_admin_token="central-secret",
        )
    )
    source = db.query(AdminMcpServer).filter_by(server_id="admin_token_mcp").one()
    assert decrypt_mcp_headers(source.headers)["Authorization"] == "Bearer central-secret"
    assert "central-secret" not in str(source.headers)
    listed = mcp_listing.list_market_items(db, owner_user_id="u2", viewer_user_id="u2")["items"][0]
    assert listed["credentials_managed_by_admin"] is True and listed["requires_user_credentials"] is False
    assert "central-secret" not in json.dumps(listed)


@pytest.mark.asyncio
async def test_create_market_mcp_with_oauth_defers_authorization_to_installer(db, monkeypatch):
    _patch_probe(monkeypatch, probe_fn=_fail_probe, include_admin_routes=True)
    await admin_mcp_routes.create_mcp_server(
        admin_mcp_routes.McpServerCreateRequest(
            server_id="oauth_market_mcp", display_name="OAuth Market MCP", transport="streamable_http",
            url="https://mcp.example.test/mcp", publish_to_marketplace=True,
            market_requires_auth=True, market_auth_type="oauth2",
        )
    )
    listed = mcp_listing.list_market_items(db, owner_user_id="u2", viewer_user_id="u2")["items"][0]
    assert listed["requires_auth"] is True and listed["requires_user_credentials"] is True
    assert listed["auth_config"]["default_method"] == "oauth2"
    assert listed["auth_config"]["methods"][0]["type"] == "oauth2"
    assert listed["listing_notice"]["discovery_mode"] == "per_install"


@pytest.mark.asyncio
async def test_move_existing_published_server_removes_global_installation(db, monkeypatch):
    source, _ = await _publish_admin_source(db, monkeypatch, "published_global", link_as_installation=True)
    assert db.query(McpMarketInstallation).count() == 1
    moved = await mcp_publishing.publish_admin_server(
        source.server_id,
        mcp_publishing.Publication(category="信息检索", version="1.0.1", link_as_installation=False),
    )
    db.refresh(source)
    assert moved["installed"] is False and source.is_enabled is False
    assert source.extra_config["market_source_only"] is True
    assert db.query(McpMarketInstallation).count() == 0


def test_edit_market_metadata_propagates_to_existing_installations(db, monkeypatch):
    item, version = _approved_market(db)
    installed_server = AdminMcpServer(
        server_id="installed_acme", display_name=item.display_name, description=item.description,
        transport=version.transport, url=version.url, is_enabled=True, owner_user_id="u2",
    )
    db.add(installed_server)
    db.flush()
    db.add(
        McpMarketInstallation(
            install_id="mcpins_edit", slug=item.slug, version_id=version.version_id,
            server_id=installed_server.server_id, owner_user_id="u2", status="active",
        )
    )
    db.commit()
    _patch_cache_refresh(monkeypatch)
    result = mcp_administration.update_market_item(
        db, item.slug, display_name="Acme Knowledge Search",
        description="Search the updated Acme knowledge base", user_intro="## 用途\n检索 Acme 知识库",
        category="通用工具", tags=["search", "knowledge", "search"], icon="/home/mcp/knowledge.svg",
    )
    db.refresh(installed_server)
    assert result["display_name"] == "Acme Knowledge Search" and result["updated_installations"] == 1
    assert result["tags"] == ["search", "knowledge"]
    assert (installed_server.display_name, installed_server.description, installed_server.user_intro, installed_server.icon) == (
        result["display_name"], result["description"], result["user_intro"], result["icon"],
    )
    ver = db.query(McpMarketVersion).one()
    assert ver.version == "1.0.0" and ver.tool_hash == version.tool_hash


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
