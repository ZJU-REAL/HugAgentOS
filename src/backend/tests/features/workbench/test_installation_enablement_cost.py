"""Opening a workbench plugin resolves the user's whole capability set only when it must."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from core.capabilities.plugins.resources import installation


class _Query:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_args, **_kwargs):
        return self

    def all(self):
        return list(self._rows)


class _Db:
    def __init__(self, rows):
        self._rows = rows

    def query(self, _model):
        return _Query(self._rows)


def _row(**overrides):
    values = dict(
        install_id="inst-1",
        slug="board",
        owner_user_id="u1",
        component_ids={"skills": ["board-skill"], "mcp": []},
        ui_contributions={"contributes": {}},
        import_report={},
        version="1.0.0",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture
def plugin_env(monkeypatch, tmp_path):
    calls = {"runtime_enabled": 0}
    state = {"workspace": True, "skills": []}

    def runtime_enabled(_db, _user_id):
        calls["runtime_enabled"] += 1
        return state["skills"], [], []

    monkeypatch.setattr("core.harness.registry.device_catalog.resolve_plugin", lambda *a, **k: None)
    monkeypatch.setattr("core.harness.registry.device_catalog.active", lambda: False)
    monkeypatch.setattr(
        "core.harness.registry.package_views.enabled", lambda _db, _row, _user: state["workspace"]
    )
    monkeypatch.setattr(
        "core.capabilities.catalog.resolver.resolve_all_runtime_enabled", runtime_enabled
    )
    monkeypatch.setattr(
        "core.capabilities.plugins.packaging.sources.resolve_plugin_dir", lambda _slug: tmp_path
    )
    return calls, state


def test_an_enabled_workspace_skips_the_capability_resolution(plugin_env):
    calls, _ = plugin_env
    selected = installation.resolve(_Db([_row()]), "board", "u1")
    assert selected.install_id == "inst-1"
    assert calls["runtime_enabled"] == 0


def test_an_enabled_component_still_authorizes_a_disabled_workspace(plugin_env):
    calls, state = plugin_env
    state.update(workspace=False, skills=["board-skill"])
    assert installation.resolve(_Db([_row()]), "board", "u1").slug == "board"
    assert calls["runtime_enabled"] == 1


def test_nothing_enabled_is_still_refused(plugin_env):
    _, state = plugin_env
    state.update(workspace=False, skills=["other-skill"])
    with pytest.raises(HTTPException) as refused:
        installation.resolve(_Db([_row()]), "board", "u1")
    assert refused.value.status_code == 403
