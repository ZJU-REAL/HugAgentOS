"""Installed builtin site instructions must reach the cloud download snapshot."""

import io
import json
import zipfile
from pathlib import Path

import pytest
from core.capabilities.plugins import management as plugin_service
from core.capabilities.plugins.management import projection as plugin_projection
from core.db.models import AdminMcpServer, AdminSkill, InstalledPlugin
from features.sites.builtin_upgrade import upgrade_builtin_sites
from tests.features.sites.test_local_project_site_publish import local_project

_MANIFEST = Path(__file__).resolve().parents[3] / "extensions/plugins/marketplace/sites/plugin.json"
BUNDLE_VERSION = json.loads(_MANIFEST.read_text())["version"]


@pytest.fixture
def database_only(monkeypatch):
    """Installs and upgrades stay in the database: no cache refresh, no desktop projection."""
    monkeypatch.setattr(plugin_projection, 'refresh_after_change', lambda *_: None)
    monkeypatch.setattr(plugin_projection, "_project_plugin_to_store", lambda *a, **k: None)


def installed(db, owner=None, version="1.0.0"):
    """The sites plugin as an older bundle left it."""
    plugin_service.install_plugin(db, "sites", owner_user_id=owner)
    row = db.query(InstalledPlugin).filter(InstalledPlugin.owner_user_id == owner).one()
    row.version = version
    db.commit()
    return row


def skill_named(db, row, name):
    skills = [db.get(AdminSkill, key) for key in row.component_ids["skills"]]
    return next(skill for skill in skills if skill.display_name == name)


@pytest.mark.parametrize("owner", [None, "owner"])
def test_installed_sites_upgrade_preserves_settings_and_exports_new_skill(
    local_project, database_only, owner
):
    _, factory = local_project
    from core.capabilities.manifest_protocol import skill_content_hash
    from features.marketplace.skill_archives import build_skill_zip

    with factory() as db:
        row = installed(db, owner)
        skill = skill_named(db, row, "site-builder")
        skill.skill_content = "---\nname: old-site-builder\ndescription: old\n---\n编辑无需 site_id"
        skill.is_enabled = False
        old_hash = skill_content_hash(skill.skill_content, skill.extra_files or {})
        mcp = db.get(AdminMcpServer, row.component_ids["mcp"][0])
        mcp.is_enabled = False
        mcp.url = "http://configured.example/mcp"
        mcp.headers = {"X-Test-Config": "preserved"}
        tool_name = mcp.tools_json[0]["name"]
        schema = {"type": "object", "properties": {"site_id": {"type": "string"}}}
        retired = {
            "site_kv_list", "site_kv_get", "site_kv_set", "site_kv_delete",
            "manage_legacy_site_data",
        }
        mcp.tools_json = [{**mcp.tools_json[0], "inputSchema": schema}] + [
            {"name": name, "description": "Retired shipped tool"} for name in retired
        ]
        db.commit()
        ids = dict(row.component_ids)
        assert upgrade_builtin_sites(db) == 1
        assert row.version == BUNDLE_VERSION
        assert row.component_ids == ids
        assert skill.is_enabled is False
        assert mcp.is_enabled is False
        assert mcp.url == "http://configured.example/mcp"
        assert mcp.headers == {"X-Test-Config": "preserved"}
        assert next(t for t in mcp.tools_json if t["name"] == tool_name)["inputSchema"] == schema
        assert "list_sites" in skill.skill_content
        assert "编辑必须显式传原 site_id" in skill.skill_content
        assert "均无需 site_id" not in str(mcp.tools_json)
        assert retired.isdisjoint(tool["name"] for tool in mcp.tools_json)
        assert skill_content_hash(skill.skill_content, skill.extra_files or {}) != old_hash
        exported = build_skill_zip(skill.skill_id, skill.skill_content, skill.extra_files or {})
        with zipfile.ZipFile(io.BytesIO(exported)) as archive:
            text = archive.read(
                next(n for n in archive.namelist() if n.endswith("SKILL.md"))
            ).decode()
            assert "list_sites" in text
        assert upgrade_builtin_sites(db) == 0
        plugin_service.uninstall_plugin(db, row.install_id, owner_user_id=owner)
        assert upgrade_builtin_sites(db) == 0


@pytest.mark.parametrize("source,version", [("imported_codex", "1.0.0"), ("builtin", "9.0.0")])
def test_sites_upgrade_skips_custom_and_newer_installs(
    local_project, database_only, source, version
):
    _, factory = local_project
    with factory() as db:
        row = installed(db, version=version)
        row.source = source
        db.commit()
        assert upgrade_builtin_sites(db) == 0
        assert row.version == version


def test_site_upgrade_refreshes_only_matching_local_projection(local_project, monkeypatch):
    from features.desktop.capabilities import plugins, registry, store

    root, factory = local_project
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(root.parent / "caps"))
    monkeypatch.setattr(registry, "SessionLocal", factory)
    monkeypatch.setattr(plugin_projection, 'refresh_after_change', lambda *_: None)
    with factory() as db:
        row = installed(db)
        # The existing projection starts disabled and at the older bundle version.
        existing = registry.get("plugin:local:sites")
        comp = store.get("plugin", "local", "sites", existing.resolved_revision)
        definition = plugins.load_manifest(comp)
        definition["version"] = "1.0.0"
        plugins.publish_local_plugin(definition, owner_user_id=None)
        registry.set_enabled("plugin:local:sites", False)
        before = registry.get("plugin:local:sites")
        edges = registry.components_of(before.install_id)
        assert upgrade_builtin_sites(db) == 1
        after = registry.get(before.install_id)
        assert after.version == BUNDLE_VERSION
        assert after.enabled is False
        assert registry.components_of(after.install_id) == edges
        assert after.payload["db_install_id"] == row.install_id
        assert after.resolved_revision != before.resolved_revision
        manifest = plugins.load_manifest(
            store.get("plugin", "local", "sites", after.resolved_revision)
        )
        assert manifest["version"] == BUNDLE_VERSION
        # A same-slug private row must not overwrite the global projection.
        monkeypatch.setattr(plugin_projection, "_project_plugin_to_store", lambda *a, **k: None)
        installed(db, "owner")
        assert upgrade_builtin_sites(db) == 1
        assert registry.get(after.install_id).payload["db_install_id"] == row.install_id
