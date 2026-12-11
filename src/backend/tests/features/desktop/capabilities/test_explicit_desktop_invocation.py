"""The actual /skill, /connector and /plugin API resolves desktop-only sources."""
from features.desktop.bridge import gateway as bridge_gateway
from features.desktop.capabilities import skill_publication

import pytest
from core.chat.operations.invocation import resolve_explicit_capability_invocation as _resolve_explicit_capability_invocation
from core.chat.schemas import ChatRequest
from features.desktop.capabilities import registry, skills, store
from features.desktop.capabilities.paths import revision_for_hash
from core.capabilities.catalog import resolver as catalog_resolver
from features.desktop.bridge import client as bridge
from fastapi import HTTPException
from tests.features.desktop.capabilities.test_cloud_plugin_binding_runtime import cloud_plugin


@pytest.fixture
def explicit_cloud(index_db, caps_root, monkeypatch):
    state, plugin, component, skill = cloud_plugin(monkeypatch, index_db)
    from core.db.models import AdminMcpServer, AdminSkill, InstalledPlugin
    from features.marketplace.models import McpMarketInstallation

    with index_db() as db:
        for model in (AdminSkill, AdminMcpServer, InstalledPlugin, McpMarketInstallation):
            model.__table__.create(db.get_bind(), checkfirst=True)
    prepared = store.write_from_files(
        "skill",
        skill.profile_id,
        skill.key,
        revision_for_hash(skill.content_hash),
        {"SKILL.md": "private script"},
    )
    registry.set_state(skill.install_id, "ready", resolved_revision=prepared.revision)
    monkeypatch.setattr(
        catalog_resolver, "get_runtime_catalog", lambda *a, **k: {"skills": [], "mcp": []}
    )
    monkeypatch.setattr(bridge_gateway, 'local_server_ids', lambda: set())
    monkeypatch.setattr(bridge_gateway, 'mcp_json_local_declarations', lambda: {})
    context = {
        "profile": skill.profile_id,
        "servers": [{"server_id": "pack-search", "tools": [{"name": "search"}]}],
    }
    monkeypatch.setattr(bridge_gateway, 'bridge_context', lambda: context)
    return index_db, plugin, skill, context


@pytest.mark.parametrize(
    "field, selected",
    [
        ("skill_id", "pack-skill"),
        ("connector_id", "pack-search"),
        ("plugin_id", "pack@cloud-owner"),
    ],
)
def test_real_chat_selection_accepts_authorized_cloud_only_source(explicit_cloud, field, selected):
    factory, plugin, skill, context = explicit_cloud
    with factory() as db:
        request = _resolve_explicit_capability_invocation(
            db,
            ChatRequest(
                chat_id="test-explicit", message="use selected capability", **{field: selected}
            ),
            "local-owner",
        )
    if field == "plugin_id":
        assert request.plugin_id == plugin.install_id
        assert request._resolved_plugin_skill_ids == ["pack-skill"]
        assert request._resolved_plugin_mcp_ids == ["pack-search"]
    elif field == "connector_id":
        assert request._resolved_mcp_ids == ["pack-search"]
    else:
        assert request.skill_id == "pack-skill"


@pytest.mark.parametrize(
    "field, selected",
    [
        ("skill_id", "pack-skill"),
        ("connector_id", "pack-search"),
        ("plugin_id", "pack@cloud-owner"),
    ],
)
def test_real_chat_selection_rejects_other_account(explicit_cloud, field, selected):
    factory, plugin, skill, context = explicit_cloud
    with factory() as db, pytest.raises(HTTPException) as denied:
        _resolve_explicit_capability_invocation(
            db,
            ChatRequest(chat_id="test-explicit", message="use", **{field: selected}),
            "another-user",
        )
    assert denied.value.status_code == 403


def test_empty_mcp_schema_cannot_be_revived(explicit_cloud):
    factory, plugin, skill, context = explicit_cloud
    context["servers"][0]["tools"] = []
    with factory() as db:
        allowed = catalog_resolver.resolve_explicit_runtime_capabilities(
            db, "local-owner", skill_ids=[], mcp_ids=["pack-search"]
        )
    assert allowed == ([], [], [], ["pack-search"])


def test_explicit_selection_uses_ready_cloud_skill_switched_off(explicit_cloud):
    """Like the web catalog: the switch governs default assembly, not selection."""
    factory, plugin, skill, context = explicit_cloud
    registry.set_enabled(skill.install_id, False)
    with factory() as db:
        allowed = catalog_resolver.resolve_explicit_runtime_capabilities(
            db, "local-owner", skill_ids=["pack-skill"], mcp_ids=[]
        )
    assert allowed == (["pack-skill"], [], [], [])
    # The default answer is unchanged: a switched-off skill is not assembled.
    assert "pack-skill" not in skills.resolve_for_user("local-owner").chosen


def test_explicit_selection_does_not_revive_a_switched_off_skill_without_files(explicit_cloud):
    factory, plugin, skill, context = explicit_cloud
    registry.set_enabled(skill.install_id, False)
    registry.set_state(skill.install_id, "pending")
    with factory() as db:
        allowed = catalog_resolver.resolve_explicit_runtime_capabilities(
            db, "local-owner", skill_ids=["pack-skill"], mcp_ids=[]
        )
    assert allowed == ([], [], ["pack-skill"], [])


def test_cloud_skill_name_conflict_retains_selection_without_grant(explicit_cloud):
    factory, plugin, skill, context = explicit_cloud
    from core.capabilities.manifest_protocol import skill_content_hash

    body = "different local bytes"
    skill_publication.publish_local_skill(
        "pack-skill",
        files={"SKILL.md": body},
        content_hash=skill_content_hash(body, {}),
        owner_user_id="local-owner",
    )
    with factory() as db:
        request = _resolve_explicit_capability_invocation(
            db,
            ChatRequest(chat_id="test-explicit", message="use", skill_id="pack-skill"),
            "local-owner",
        )
    assert request.skill_id == "pack-skill"
    assert request._resolved_skill_ids == []
    assert request._resolved_mcp_ids == []
