"""Upgrade existing desktop managers without changing component identities."""

import json
import pytest
from features.desktop.capabilities import registry
from core.foundation.db.engine import Base
from core.foundation.db.models import AdminSkill, AdminMcpServer, InstalledPlugin, ContentBlock
from features.desktop.local.plugins import legacy_migration as migration
from features.desktop.local import management_migration as skill_migration
from tests.db_support import share_factory


@pytest.fixture
def legacy(index_db, caps_root, monkeypatch):
    Base.metadata.create_all(index_db.kw["bind"])
    share_factory(monkeypatch, index_db)
    monkeypatch.setattr('core.capabilities.mcp.configured_servers.SessionLocal', index_db)
    monkeypatch.setattr('features.desktop.capabilities.device_catalog.active', lambda: False)
    monkeypatch.setattr('features.desktop.capabilities.skill_account.account_authorized_for', lambda _: False)
    return index_db


@pytest.mark.parametrize("projected", [False, True])
def test_old_local_manager_upgrades_and_remains_usable(legacy, projected):
    from core.capabilities.plugins.packaging.sources import make_server_id as _make_server_id
    from core.foundation.config.settings import settings
    from extensions.mcp_servers._ports import PORTS

    with legacy() as db:
        mid = _make_server_id("skill-manager", "skill_manager", "owner")
        db.add(
            AdminMcpServer(
                server_id=mid,
                display_name="Manager",
                transport="streamable_http",
                url=f"http://{settings.server.mcp_host}:{PORTS['skill_manager']}/mcp/",
                source_plugin="skill-manager",
                owner_user_id="owner",
            )
        )
        sid = _legacy_plugin_with_child(db, "skill-manager", "owner", mcp=[mid], child="skill-creator")
    if projected:
        from features.desktop.capabilities.plugins import publish_local_plugin
        publish_local_plugin({"slug": "skill-manager", "name": "Skill manager",
                              "install_id": "skill-manager@owner",
                              "components": {"skills": [sid], "mcp": [mid]}},
                             owner_user_id="owner")
    assert migration.migrate() == 1
    assert migration.migrate() == 0
    from features.desktop.capabilities.local_plugin_runtime import configs
    from features.desktop.capabilities import device_catalog

    assert "install_skill" in [x["name"] for x in configs("owner")[mid]["manifest_tools"]]
    entry = device_catalog.plugin_entries(user_id="owner")[0]
    assert entry["skills"] == [sid]
    assert entry["mcp"] == [mid]
    assert not configs("other")
    with legacy() as db:
        assert not db.query(InstalledPlugin).count()
        assert not db.query(AdminSkill).count()
        backup = db.query(ContentBlock).filter(ContentBlock.id.like("local-plugin-v1:%")).one()
        from core.foundation.infra.crypto import decrypt_secret

        restored = json.loads(decrypt_secret(backup.payload["encrypted"]))
        assert restored["skills"][0]["skill_content"].endswith("Body")
    from features.desktop.local.plugins import service as local_plugin_service

    current = local_plugin_service.get("owner", entry["install_id"])
    local_plugin_service.uninstall("owner", current["install_id"], current["revision"])
    assert migration.migrate() == 0
    assert not device_catalog.plugin_entries(user_id="owner")


def test_personal_skill_migrates_once_without_resurrection(legacy):
    with legacy() as db:
        db.add(
            AdminSkill(
                skill_id="legacy-skill",
                display_name="Old",
                description="Old",
                owner_user_id="owner",
                skill_content="---\nname: legacy-skill\ndescription: Legacy\n---\nBody",
            )
        )
        db.commit()
    assert skill_migration.migrate() == 1
    from features.desktop.local.skills import service as local_skill_service

    iid = registry.install_id("skill", "local", "legacy-skill")
    current = local_skill_service.get("owner", iid)
    local_skill_service.uninstall("owner", iid, current["revision"])
    assert skill_migration.migrate() == 0
    assert registry.get(iid).state == "removed"
    with legacy() as db:
        assert (
            db.query(ContentBlock).filter(ContentBlock.id.like("local-management-v1:%")).count()
            == 1
        )


def test_local_plugin_migration_finishes_before_catalog_snapshots():
    from api import lifecycle
    steps = list(lifecycle._startup_steps())
    by_name = {step.__name__: (index, gate, roles, scope)
               for index, (step, _, gate, roles, scope) in enumerate(steps)}
    index, gate, roles, scope = by_name["_startup_migrate_local_capabilities"]
    assert gate and roles == lifecycle._ALL_ROLES and scope is lifecycle._SINGLETON
    assert by_name["_startup_seed_default_plugins"][0] < index
    assert index < by_name["_startup_backfill_tool_schemas"][0]


def test_invalid_legacy_package_keeps_its_rows_and_does_not_stop_startup(legacy):
    with legacy() as db:
        db.add(
            InstalledPlugin(
                install_id="broken@owner",
                slug="broken",
                name="Broken",
                source="imported_codex",
                owner_user_id="owner",
            )
        )
        db.add(
            AdminSkill(
                skill_id="broken-skill",
                display_name="Broken",
                description="Broken",
                skill_content="missing metadata",
                source_plugin="broken",
                owner_user_id="owner",
            )
        )
        db.commit()
    assert migration.migrate() == 0
    with legacy() as db:
        assert db.get(InstalledPlugin, "broken@owner") is not None
        assert db.get(AdminSkill, "broken-skill") is not None
    assert not registry.list_installations(kind="plugin")


def _legacy_plugin_with_child(db, slug, owner, mcp=(), child="designer"):
    from core.capabilities.plugins.packaging.sources import make_skill_id as _make_skill_id

    sid = _make_skill_id(slug, child, owner)
    db.add(InstalledPlugin(install_id=f"{slug}@{owner}", slug=slug, name=slug, version="1.0.0",
                           source="builtin", owner_user_id=owner,
                           component_ids={"skills": [sid], "mcp": list(mcp)}))
    db.add(AdminSkill(skill_id=sid, display_name="Designer", description="Old",
                      skill_content=f"---\nname: {sid}\ndescription: Designer\n---\nBody",
                      source_plugin=slug, owner_user_id=owner))
    db.commit()
    return sid


@pytest.mark.parametrize("row_owner,state", [
    ("intruder", "ready"),
    ("intruder", "removed"),  # another user's tombstone is never taken over
    ("owner", "ready"),  # a live component of another plugin, same user
])
def test_conflicting_component_blocks_plugin_migration(legacy, row_owner, state):
    from core.capabilities.reference import local_ref

    with legacy() as db:
        sid = _legacy_plugin_with_child(db, "agent-manager", "owner")
    iid = "skill:local:" + sid
    registry.upsert(profile_id="local", ref=local_ref("skill", sid), source="local",
                    source_plugin="other-plugin",
                    payload={"from_db": False, "owner_user_id": row_owner})
    registry.set_state(iid, "ready")
    if state == "removed":
        registry.mark_removed(iid)
    assert migration.migrate() == 0
    with legacy() as db:
        assert db.get(InstalledPlugin, "agent-manager@owner") is not None
    row = registry.get(iid)
    assert row.source_plugin == "other-plugin" and row.payload["owner_user_id"] == row_owner
    # The rows left behind collide with that installation at every skill refresh.
    from features.desktop.capabilities.local_projection import sync_local_skills
    sync_local_skills()
    assert registry.get(iid).source_plugin == "other-plugin"


def test_plugin_with_headers_stays_and_the_others_migrate(legacy):
    from core.capabilities.plugins.packaging.sources import make_server_id

    with legacy() as db:
        mid = make_server_id("aa-headers", "remote", "owner")
        db.add(AdminMcpServer(server_id=mid, display_name="Remote", transport="streamable_http",
                              url="https://mcp.example/mcp", headers={"Authorization": "x"},
                              source_plugin="aa-headers", owner_user_id="owner"))
        _legacy_plugin_with_child(db, "aa-headers", "owner", mcp=[mid], child="stuck")
        _legacy_plugin_with_child(db, "zz-plain", "owner", child="moved")
    assert migration.migrate() == 1
    with legacy() as db:
        assert [row.slug for row in db.query(InstalledPlugin)] == ["aa-headers"]
        assert db.get(AdminMcpServer, mid) is not None
        assert db.query(ContentBlock).filter(ContentBlock.id.like("local-plugin-v1:%")).count() == 1
    assert [i.payload["legacy_ids"][1] for i in registry.list_installations(kind="plugin")] == ["zz-plain"]


def test_one_bad_legacy_skill_does_not_stop_the_others(legacy):
    with legacy() as db:
        for sid, content in (("bad-skill", "missing metadata"),
                             ("good-skill", "---\nname: good-skill\ndescription: Good\n---\nBody")):
            db.add(AdminSkill(skill_id=sid, display_name=sid, description=sid,
                              owner_user_id="owner", skill_content=content))
        db.commit()
    assert skill_migration.migrate() == 1
    with legacy() as db:
        assert [row.skill_id for row in db.query(AdminSkill)] == ["bad-skill"]
