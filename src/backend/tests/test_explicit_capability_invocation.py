from core.capabilities.skills import loader_factory as loader_factory_module
from types import SimpleNamespace

import pytest
from core.agent_runtime.skills import _build_skill_injection
from core.chat.schemas import ChatRequest
from core.capabilities.catalog import resolver as catalog_resolver
from core.db.models import AdminMcpServer, AdminSkill, CatalogOverride, InstalledPlugin, UserShadow
from core.capabilities.plugins import management as plugin_service
from core.chat.operations.invocation import resolve_explicit_capability_invocation as _resolve_explicit_capability_invocation
from fastapi import HTTPException


def _runtime_catalog(*_args, **_kwargs):
    return {
        "skills": [
            {"id": "public-skill", "enabled": True},
            {"id": "admin-disabled-skill", "enabled": False},
        ],
        "mcp": [
            {"id": "public-mcp", "enabled": True},
            {"id": "admin-disabled-mcp", "enabled": False},
        ],
    }


def test_explicit_resolution_uses_installation_not_enabled_switch(db_session, monkeypatch):
    monkeypatch.setattr(catalog_resolver, "get_runtime_catalog", _runtime_catalog)
    db_session.add(UserShadow(user_id="user-a", username="User A"))
    db_session.add_all(
        [
            CatalogOverride(user_id="user-a", kind="skill", item_id="public-skill", enabled=False),
            CatalogOverride(user_id="user-a", kind="mcp", item_id="public-mcp", enabled=False),
            AdminSkill(
                skill_id="private-skill",
                skill_content="# Private",
                display_name="Private",
                description="Private",
                owner_user_id="user-a",
                is_enabled=False,
                dep_status="ready",
            ),
            AdminSkill(
                skill_id="admin-disabled-skill",
                skill_content="# Installed",
                display_name="Installed",
                description="Installed",
                owner_user_id=None,
                is_enabled=False,
                dep_status="ready",
            ),
            AdminSkill(
                skill_id="dependency-blocked-skill",
                skill_content="# Blocked",
                display_name="Blocked",
                description="Blocked",
                owner_user_id="user-a",
                is_enabled=False,
                dep_status="installing",
            ),
            AdminSkill(
                skill_id="foreign-skill",
                skill_content="# Foreign",
                display_name="Foreign",
                description="Foreign",
                owner_user_id="user-b",
                is_enabled=True,
                dep_status="ready",
            ),
            AdminMcpServer(
                server_id="admin-disabled-mcp",
                display_name="Installed public MCP",
                owner_user_id=None,
                is_enabled=False,
            ),
            AdminMcpServer(
                server_id="private-mcp",
                display_name="Private MCP",
                owner_user_id="user-a",
                is_enabled=False,
            ),
        ]
    )
    db_session.commit()

    allowed_skills, allowed_mcps, unavailable_skills, unavailable_mcps = (
        catalog_resolver.resolve_explicit_runtime_capabilities(
            db_session,
            "user-a",
            skill_ids=[
                "public-skill",
                "private-skill",
                "admin-disabled-skill",
                "foreign-skill",
                "dependency-blocked-skill",
                "missing-skill",
            ],
            mcp_ids=["public-mcp", "private-mcp", "admin-disabled-mcp", "missing-mcp"],
        )
    )

    assert allowed_skills == ["public-skill", "private-skill", "admin-disabled-skill"]
    assert allowed_mcps == ["public-mcp", "private-mcp", "admin-disabled-mcp"]
    assert unavailable_skills == ["foreign-skill", "dependency-blocked-skill", "missing-skill"]
    assert unavailable_mcps == ["missing-mcp"]


def test_direct_selected_installed_skill_ignores_global_off(db_session, monkeypatch):
    monkeypatch.setattr(catalog_resolver, "get_runtime_catalog", _runtime_catalog)
    db_session.add(
        AdminSkill(
            skill_id="admin-disabled-skill",
            skill_content="# Installed",
            display_name="Installed",
            description="Installed",
            owner_user_id=None,
            is_enabled=False,
            dep_status="ready",
        )
    )
    db_session.commit()

    request = ChatRequest(
        chat_id="chat-1", message="create report", skill_id="admin-disabled-skill"
    )
    resolved = _resolve_explicit_capability_invocation(db_session, request, "user-a")

    assert resolved.skill_id == "admin-disabled-skill"


def test_public_skill_selection_prefers_current_users_private_install(db_session, monkeypatch):
    from core.capabilities.skills.installation import compute_install_id as compute_install_id

    monkeypatch.setattr(catalog_resolver, "get_runtime_catalog", _runtime_catalog)
    private_id = compute_install_id("admin-disabled-skill", "user-a")
    db_session.add_all(
        [
            AdminSkill(
                skill_id="admin-disabled-skill",
                skill_content="# Global",
                display_name="Global",
                description="Global",
                is_enabled=False,
                dep_status="ready",
            ),
            AdminSkill(
                skill_id=private_id,
                skill_content="# Private",
                display_name="Private",
                description="Private",
                owner_user_id="user-a",
                is_enabled=False,
                dep_status="ready",
            ),
        ]
    )
    db_session.commit()

    request = ChatRequest(
        chat_id="chat-1", message="create report", skill_id="admin-disabled-skill"
    )
    resolved = _resolve_explicit_capability_invocation(db_session, request, "user-a")

    assert resolved.skill_id == private_id


def test_plugin_id_is_authoritative_and_unavailable_components_are_skipped(db_session, monkeypatch):
    monkeypatch.setattr(catalog_resolver, "get_runtime_catalog", _runtime_catalog)
    db_session.add(
        InstalledPlugin(
            install_id="office@user-a",
            slug="office",
            name="办公插件",
            owner_user_id="user-a",
            component_ids={
                "skills": ["public-skill", "admin-disabled-skill"],
                "mcp": ["public-mcp", "admin-disabled-mcp"],
            },
        )
    )
    db_session.commit()
    request = ChatRequest(
        chat_id="chat-1",
        message="处理材料",
        plugin_id="office@user-a",
        plugin_name="伪造名称",
    )

    resolved = _resolve_explicit_capability_invocation(db_session, request, "user-a")

    assert resolved.plugin_name == "办公插件"
    assert resolved._resolved_skill_ids == ["public-skill", "admin-disabled-skill"]
    assert resolved._resolved_mcp_ids == ["public-mcp", "admin-disabled-mcp"]
    assert resolved._resolved_plugin_skill_ids == ["public-skill", "admin-disabled-skill"]
    assert resolved._resolved_plugin_mcp_ids == ["public-mcp", "admin-disabled-mcp"]


def test_explicit_plugin_injection_guides_optional_usage():
    hint = _build_skill_injection(
        {
            "mcp_ids": ["security-mcp"],
            "plugin_name": "安全管理",
        }
    )

    assert hint is not None
    assert "请优先" in hint["content"]
    assert "这不是可忽略的偏好" not in hint["content"]
    assert "系统会强制" not in hint["content"]


def test_explicit_skill_injection_guides_skill_loading(monkeypatch):
    import core.capabilities.skills.loader as skill_loader

    fake_loader = SimpleNamespace(
        load_all_metadata=lambda: {"security-overview": SimpleNamespace(name="安全概览")},
        get_skill_dir=lambda _skill_id: "/tmp/security-overview",
    )
    monkeypatch.setattr(loader_factory_module, 'get_skill_loader', lambda: fake_loader)
    hint = _build_skill_injection(
        {
            "skill_id": "security-overview",
            "skill_name": "安全概览",
        }
    )

    assert hint is not None
    assert "请优先" in hint["content"]
    assert "这不是可忽略的偏好" not in hint["content"]
    assert "/workspace/skills/security-overview/SKILL.md" in hint["content"]
    assert "回答前必须" not in hint["content"]


def test_explicit_skill_missing_from_catalog_is_found_in_run_loader(monkeypatch):
    catalog = SimpleNamespace(load_all_metadata=lambda: {}, get_skill_dir=lambda _sid: None)
    run_loader = SimpleNamespace(
        load_all_metadata=lambda: {"feishu-sync": SimpleNamespace(name="飞书表格一键同步")},
        get_skill_dir=lambda _sid: "/tmp/feishu-sync",
    )
    monkeypatch.setattr(loader_factory_module, "get_skill_loader", lambda: catalog)
    context = {"skill_id": "feishu-sync", "skill_name": "飞书表格一键同步"}

    hint = _build_skill_injection(context, loaders=[catalog, run_loader])

    assert "/feishu-sync/SKILL.md" in hint["content"]
    assert "飞书表格一键同步" in hint["content"]
    assert "当前不可用" not in hint["content"]


def test_catalog_skill_does_not_list_the_run_loader(monkeypatch):
    catalog = SimpleNamespace(
        load_all_metadata=lambda: {"feishu-sync": SimpleNamespace(name="x")},
        get_skill_dir=lambda _sid: "/tmp/feishu-sync",
    )

    def unexpected():
        raise AssertionError("run loader listed although the catalog resolved every skill")

    run_loader = SimpleNamespace(load_all_metadata=unexpected, get_skill_dir=lambda _sid: None)
    hint = _build_skill_injection({"skill_id": "feishu-sync"}, loaders=[catalog, run_loader])
    assert "/feishu-sync/SKILL.md" in hint["content"]


def test_unavailable_explicit_skill_is_named_to_the_model(monkeypatch):
    catalog = SimpleNamespace(load_all_metadata=lambda: {}, get_skill_dir=lambda _sid: None)
    monkeypatch.setattr(loader_factory_module, "get_skill_loader", lambda: catalog)

    hint = _build_skill_injection({"skill_id": "feishu-sync", "skill_name": "飞书表格一键同步"})

    assert "飞书表格一键同步" in hint["content"]
    assert "当前不可用" in hint["content"]
    assert "view_text_file" not in hint["content"]


@pytest.mark.parametrize("field_name", ["skill_ids", "mcp_ids"])
def test_legacy_client_expanded_plugin_components_are_rejected(field_name):
    with pytest.raises(ValueError, match="client-expanded capability fields are not supported"):
        ChatRequest(
            chat_id="chat-1",
            message="处理材料",
            plugin_name="旧版插件",
            **{field_name: ["client-declared-component"]},
        )


def test_plugin_display_name_without_installation_id_is_rejected():
    with pytest.raises(ValueError, match="plugin_id is required"):
        ChatRequest(chat_id="chat-1", message="处理材料", plugin_name="旧版插件")


def test_foreign_plugin_install_cannot_be_invoked(db_session, monkeypatch):
    monkeypatch.setattr(catalog_resolver, "get_runtime_catalog", _runtime_catalog)
    db_session.add(
        InstalledPlugin(
            install_id="office@user-b",
            slug="office",
            name="办公插件",
            owner_user_id="user-b",
            component_ids={"skills": ["public-skill"]},
        )
    )
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        _resolve_explicit_capability_invocation(
            db_session,
            ChatRequest(
                chat_id="chat-1",
                message="处理材料",
                plugin_id="office@user-b",
                plugin_name="办公插件",
            ),
            "user-a",
        )

    assert exc_info.value.status_code == 403


def test_installed_plugin_distinguishes_personal_enabled_from_hard_callability(
    db_session, monkeypatch
):
    monkeypatch.setattr(
        catalog_resolver,
        "resolve_all_runtime_enabled",
        lambda *_args, **_kwargs: ([], [], []),
    )
    db_session.add_all(
        [
            AdminSkill(
                skill_id="callable-plugin-skill",
                skill_content="# Callable",
                display_name="Callable",
                description="Callable",
                owner_user_id=None,
                source_plugin="callable-plugin",
                is_enabled=True,
                dep_status="ready",
            ),
            AdminSkill(
                skill_id="blocked-plugin-skill",
                skill_content="# Blocked",
                display_name="Blocked",
                description="Blocked",
                owner_user_id=None,
                source_plugin="blocked-plugin",
                is_enabled=False,
                dep_status="ready",
            ),
            InstalledPlugin(
                install_id="callable-plugin@global",
                slug="callable-plugin",
                name="Callable plugin",
                owner_user_id=None,
                component_ids={"skills": ["callable-plugin-skill"]},
            ),
            InstalledPlugin(
                install_id="blocked-plugin@global",
                slug="blocked-plugin",
                name="Blocked plugin",
                owner_user_id=None,
                component_ids={"skills": ["blocked-plugin-skill"]},
            ),
        ]
    )
    db_session.commit()

    items = plugin_service.list_installed(
        db_session,
        owner_user_id="user-a",
        include_global=True,
    )
    by_id = {item["install_id"]: item for item in items}

    assert by_id["callable-plugin@global"]["enabled"] is False
    assert by_id["callable-plugin@global"]["callable"] is True
    assert by_id["blocked-plugin@global"]["callable"] is True


def test_explicit_disabled_connector_is_loaded_but_not_ambient(monkeypatch):
    import core.capabilities.mcp.service as mcp_service
    from core.llm.factory.tools import mcp_config as factory_mcp_config

    class FakeMcpService:
        def get_all_servers(self, enabled_only=True):
            if enabled_only:
                return {"enabled": {"transport": "streamable_http"}}
            return {
                "enabled": {"transport": "streamable_http"},
                "installed-off": {"transport": "streamable_http"},
            }

    monkeypatch.setattr(
        mcp_service.McpServerConfigService,
        "get_instance",
        classmethod(lambda _cls: FakeMcpService()),
    )
    assert factory_mcp_config.effective_mcp_server_keys(
        None, None, enabled_mcp_ids=["installed-off"]
    ) == ["installed-off"]
    assert set(factory_mcp_config._filter_mcp_servers_by_keys(["installed-off"])) == {
        "installed-off"
    }
    assert factory_mcp_config.effective_mcp_server_keys(
        None, None, enabled_mcp_ids=["enabled"]
    ) == ["enabled"]
