"""Opening a workbench plugin resolves the user's whole capability set only when it must."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from core.capabilities.plugin_resources import installation
from fastapi import HTTPException


@pytest.mark.parametrize(
    "workspace,skills,resolutions,allowed",
    [(True, [], 0, True), (False, ["board-skill"], 1, True), (False, ["other-skill"], 1, False)],
)
def test_enabled_workspace_or_component_authorizes(
    monkeypatch, tmp_path, workspace, skills, resolutions, allowed
):
    row = SimpleNamespace(
        install_id="inst-1",
        slug="board",
        owner_user_id="u1",
        component_ids={"skills": ["board-skill"], "mcp": []},
        ui_contributions={"contributes": {}},
        import_report={},
        version="1.0.0",
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = [row]
    runtime_enabled = MagicMock(return_value=(skills, [], []))
    registry = "core.foundation.harness.registry."
    monkeypatch.setattr(registry + "device_catalog.resolve_plugin", lambda *a, **k: None)
    monkeypatch.setattr(registry + "device_catalog.active", lambda: False)
    monkeypatch.setattr(installation, "workspace_enabled", lambda *_: workspace)
    monkeypatch.setattr(
        "core.capabilities.catalog.resolver.resolve_all_runtime_enabled", runtime_enabled
    )
    monkeypatch.setattr(installation, "resolve_plugin_dir", lambda _slug: tmp_path)
    if allowed:
        assert installation.resolve(db, "board", "u1").install_id == "inst-1"
    else:
        with pytest.raises(HTTPException) as refused:
            installation.resolve(db, "board", "u1")
        assert refused.value.status_code == 403
    assert runtime_enabled.call_count == resolutions
