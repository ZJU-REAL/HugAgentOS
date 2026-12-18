"""CE first-boot defaults shared by browser/Compose deployments."""

import importlib
from types import SimpleNamespace

import pytest
from core.db.models import AdminMcpServer, ContentBlock, InstalledPlugin
from core.capabilities.plugins import management as plugin_service
from features.workbench.ui import contributions as plugin_ui
from core.capabilities.constants import DEFAULT_BOOTSTRAP_MARKER_ID


@pytest.fixture(autouse=True)
def isolated_catalog_caches():
    # Each test uses a fresh DB; process-wide catalog snapshots must not leak
    # from earlier API/plugin tests into this bootstrap contract.
    from core.capabilities.catalog.runtime import invalidate_runtime_catalog_cache
    from core.capabilities.catalog.resolver import invalidate_capability_cache

    invalidate_runtime_catalog_cache()
    invalidate_capability_cache()
    yield
    invalidate_runtime_catalog_cache()
    invalidate_capability_cache()


def test_ce_default_plugins_bootstrap_once_and_are_globally_available(db_session):
    assert plugin_service.ensure_default_plugins_bootstrapped(db_session) is True

    installs = (
        db_session.query(InstalledPlugin)
        .filter(InstalledPlugin.owner_user_id.is_(None))
        .order_by(InstalledPlugin.slug)
        .all()
    )
    assert [row.slug for row in installs] == ["automation", "sites", "skill-manager", "visualize"]
    assert all(row.created_by == "system_bootstrap" for row in installs)

    plugin_mcps = {
        row.source_plugin: row
        for row in db_session.query(AdminMcpServer)
        .filter(AdminMcpServer.owner_user_id.is_(None))
        .filter(AdminMcpServer.source_plugin.is_not(None))
        .all()
    }
    assert set(plugin_mcps) == {"automation", "skill-manager", "sites"}
    assert all(row.is_enabled is True for row in plugin_mcps.values())

    visible_to_user = plugin_service.list_installed(
        db_session,
        owner_user_id="fresh_ce_user",
        include_global=True,
    )
    assert {item["slug"] for item in visible_to_user} == {
        "automation",
        "skill-manager",
        "sites",
        "visualize",
    }
    assert all(item["enabled"] is True for item in visible_to_user)

    marker = db_session.get(ContentBlock, DEFAULT_BOOTSTRAP_MARKER_ID)
    assert marker.payload == {
        "version": 1,
        "plugins": ["automation", "skill-manager", "sites", "visualize"],
    }
    assert plugin_service.ensure_default_plugins_bootstrapped(db_session) is False


def test_default_plugin_marker_preserves_later_user_uninstall(db_session):
    plugin_service.ensure_default_plugins_bootstrapped(db_session)
    plugin_service.uninstall_plugin(
        db_session,
        "sites@global",
        owner_user_id=None,
    )

    assert plugin_service.ensure_default_plugins_bootstrapped(db_session) is False
    assert db_session.get(InstalledPlugin, "sites@global") is None


@pytest.mark.asyncio
async def test_ce_compose_startup_runs_default_plugin_bootstrap(monkeypatch):
    app_module = importlib.import_module("api.startup.plugins")
    engine_module = importlib.import_module("core.db.engine")
    calls = []

    class FakeSession:
        def close(self):
            calls.append("close")

    session = FakeSession()
    monkeypatch.setattr(
        app_module,
        "settings",
        SimpleNamespace(
            edition=SimpleNamespace(edition="ce"),
            deploy=SimpleNamespace(is_local=False),
        ),
    )
    monkeypatch.setattr(engine_module, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        plugin_service,
        "ensure_default_plugins_bootstrapped",
        lambda db: calls.append(db) or True,
    )
    monkeypatch.setattr(
        'core.capabilities.plugins.management.defaults.ensure_visualize_plugin_bootstrapped',
        lambda db: calls.append(("visualize", db)) or True,
    )
    # 启动钩子同时负责把 ui_contributions 与 bundle 清单对齐（存量安装回填）
    monkeypatch.setattr(
        plugin_ui,
        "refresh_builtin_ui_contributions",
        lambda db: calls.append(("refresh_ui", db)) or 0,
    )
    monkeypatch.setattr(
        'core.capabilities.plugins.management.defaults.backfill_builtin_plugin_presentation',
        lambda db: calls.append(("presentation", db)) or 0,
    )

    await app_module._startup_seed_default_plugins()

    assert calls == [session, ("visualize", session), ("refresh_ui", session), ("presentation", session), "close"]
