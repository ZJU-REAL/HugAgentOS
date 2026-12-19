"""Catalog work is proportional to what a request needs; isolated fixture DB only."""

import io
import json
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm.attributes import flag_modified

from core.auth.backend import UserContext, get_current_user
from core.db.engine import get_db
from core.db.models import InstalledPlugin, UserShadow
from tests.db_support import share_session


def package(index):
    app = {
        "schemaVersion": "1.0.0",
        "id": "reports",
        "title": f"Reports {index}",
        "target": {"kind": "plugin", "moduleId": "page"},
    }
    ui = {
        "version": 3,
        "contributes": {
            "modules": [
                {"id": "page", "surface": "workspace", "entry": "web/index.html", "grants": []}
            ],
            "applications": [app],
        },
    }
    manifest = {
        "name": f"wb-cost-{index}",
        "version": "1.0.0",
        "extensions": {"org.hugagent": {"ui": ui}},
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as z:
        z.writestr("plugin.json", json.dumps(manifest))
        z.writestr("web/index.html", f"<h1>{index}</h1>")
    return output.getvalue()


@pytest.fixture
def client(db_session, monkeypatch, tmp_path):
    monkeypatch.setenv("PLUGIN_ASSET_CACHE_DIR", str(tmp_path / "plugin-assets"))
    from api.routes.v1.plugins import router as plugins
    from features.workbench.api.workbench import router

    app = FastAPI()
    app.include_router(router)
    app.include_router(plugins)
    db_session.add(
        UserShadow(user_id="wbcost", username="WB", extra_data={"can_import_plugin": True})
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = lambda: UserContext(
        user_id="wbcost", user_center_id="wbcost", username="WB", email=""
    )
    app.dependency_overrides[get_db] = lambda: db_session
    share_session(monkeypatch, db_session)
    http = TestClient(app)
    for index in range(3):
        response = http.post(
            "/v1/plugins/import",
            files={"file": ("plugin.zip", package(index), "application/zip")},
        )
        assert response.status_code == 201, response.text
    return http


@pytest.fixture
def counted(monkeypatch):
    from features.workbench import plugin_catalog

    calls = {"resolve": 0, "validate": 0}
    resolve, validate = plugin_catalog.resolve, plugin_catalog.validate_contributions

    def counting_resolve(*args, **kwargs):
        calls["resolve"] += 1
        return resolve(*args, **kwargs)

    def counting_validate(*args, **kwargs):
        calls["validate"] += 1
        return validate(*args, **kwargs)

    monkeypatch.setattr(plugin_catalog, "resolve", counting_resolve)
    monkeypatch.setattr(plugin_catalog, "validate_contributions", counting_validate)
    monkeypatch.setattr(plugin_catalog, "_checked", {})
    return calls


def plugin_items(projection):
    return [i for i in projection["items"] if i["declaration"]["target"]["kind"] == "plugin"]


def test_readable_plugin_key_resolves_only_its_installation(client, db_session, counted):
    from features.workbench import catalog

    items = plugin_items(catalog.directory(db_session, "wbcost"))
    assert len(items) == 3
    counted.update(resolve=0, validate=0)
    for item in items:
        assert catalog.readable(db_session, "wbcost", item["applicationKey"]) == item
    assert counted["resolve"] == 3
    assert counted["validate"] == 0


def test_readable_non_plugin_key_skips_plugin_resolution(client, db_session, counted):
    from features.workbench import catalog

    item = catalog.readable(db_session, "wbcost", "builtin:automation")
    assert item["applicationKey"] == "builtin:automation"
    assert counted["resolve"] == 0


def test_unknown_plugin_key_is_still_not_found(client, db_session, counted):
    from fastapi import HTTPException
    from features.workbench import catalog

    key = plugin_items(catalog.directory(db_session, "wbcost"))[0]["applicationKey"]
    counted.update(resolve=0)
    with pytest.raises(HTTPException) as error:
        catalog.readable(db_session, "wbcost", key[:-1] + "x")
    assert error.value.status_code == 404
    assert counted["resolve"] == 0


def test_unchanged_contributions_are_validated_once(client, db_session, counted):
    from features.workbench.directory_revision import snapshot

    first, _ = snapshot(db_session, "wbcost")
    assert counted["validate"] == 3
    again, _ = snapshot(db_session, "wbcost")
    assert again == first
    assert counted["validate"] == 3


def test_changed_contributions_are_revalidated_and_change_the_revision(
    client, db_session, counted
):
    from features.workbench.directory_revision import snapshot

    first, _ = snapshot(db_session, "wbcost")
    row = db_session.query(InstalledPlugin).filter(InstalledPlugin.slug == "wb-cost-1").one()
    ui = json.loads(json.dumps(row.ui_contributions))
    ui["contributes"]["applications"][0]["title"] = "Renamed"
    row.ui_contributions = ui
    flag_modified(row, "ui_contributions")
    db_session.commit()
    second, _ = snapshot(db_session, "wbcost")
    assert counted["validate"] == 4
    assert second["revision"] != first["revision"]
    titles = {i["declaration"]["title"] for i in plugin_items(second)}
    assert titles == {"Reports 0", "Renamed", "Reports 2"}


def test_projection_does_not_alias_the_validation_memo(client, db_session, counted):
    from features.workbench import catalog, plugin_catalog

    item = plugin_items(catalog.directory(db_session, "wbcost"))[0]
    item["declaration"]["title"] = "mutated by a caller"
    admin = plugin_catalog.administrative_items(db_session)
    admin[0]["declaration"]["title"] = "mutated by a caller"
    titles = {i["declaration"]["title"] for i in plugin_items(catalog.directory(db_session, "wbcost"))}
    assert titles == {"Reports 0", "Reports 1", "Reports 2"}


def test_memo_is_independent_of_the_callers_contributions(counted):
    """Validation runs on the memo's own copy: changing the source later is seen as a change."""
    from features.workbench import plugin_catalog

    contributes = json.loads(
        json.dumps(
            {
                "modules": [
                    {"id": "page", "surface": "workspace", "entry": "web/index.html", "grants": []}
                ],
                "applications": [
                    {
                        "schemaVersion": "1.0.0",
                        "id": "reports",
                        "title": "Reports",
                        "target": {"kind": "plugin", "moduleId": "page"},
                    }
                ],
            }
        )
    )
    first = plugin_catalog.checked("install-1", contributes, None)
    contributes["applications"][0]["title"] = "Changed in place"
    contributes["applications"][0]["target"]["moduleId"] = "elsewhere"
    assert first["applications"][0]["title"] == "Reports"
    assert first["applications"][0]["target"]["moduleId"] == "page"
    assert counted["validate"] == 1
    plugin_catalog.checked("install-1", contributes, None)
    assert counted["validate"] == 2


def test_memo_entries_end_with_their_installation(client, db_session, counted):
    from features.workbench import catalog, plugin_catalog

    catalog.directory(db_session, "wbcost")
    rows = db_session.query(InstalledPlugin).all()
    assert {row.install_id for row in rows} <= set(plugin_catalog._checked)
    other = ("someone-else", {}, {"applications": [], "modules": []})
    plugin_catalog._checked["private-of-someone-else"] = other

    removed = rows[0].install_id
    db_session.delete(rows[0])
    db_session.commit()
    catalog.directory(db_session, "wbcost")
    assert removed not in plugin_catalog._checked
    assert {row.install_id for row in rows[1:]} <= set(plugin_catalog._checked)
    # Another user's installation is not this listing's to judge.
    assert plugin_catalog._checked["private-of-someone-else"] is other
