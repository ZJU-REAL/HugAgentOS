"""CLI composes package providers before installing default or selected plugins."""
from unittest.mock import Mock
from tests.db_support import share_factory


def test_cli_install_initializes_package_sources(monkeypatch):
    import cli
    from core.foundation.db import engine
    from core.capabilities.plugins import management
    from core.foundation.harness.registry import packages
    monkeypatch.setattr(packages.package_source_state(), 'sources', {})
    monkeypatch.setattr(packages.package_source_state(), 'upgrade_policy', None)
    db = Mock()
    share_factory(monkeypatch, lambda: db)
    seen = []
    def install(session, slug, **kwargs):
        assert session is db
        assert packages.package_source("marketplace") is not None
        assert packages.package_upgrade_policy() is not None
        seen.append(slug)
    monkeypatch.setattr(management, "install_plugin", install)
    assert cli.install_plugins(["automation", "sites"]) == ["automation", "sites"]
    assert seen == ["automation", "sites"]
    db.close.assert_called_once()
