"""Catalog work is proportional to what a request needs; isolated fixture DB only."""

import json

import pytest
from sqlalchemy.orm.attributes import flag_modified

from core.foundation.db.models import InstalledPlugin, UserShadow
from tests.features.workbench.workbench_plugin_support import import_package, package as base, ui_of
from tests.http_support import make_api_client, make_user


def package(index):
    def _name(manifest):
        manifest["name"] = f"wb-cost-{index}"
        ui_of(manifest)["applications"][0]["title"] = f"Reports {index}"

    return base(html=f"<h1>{index}</h1>", mutate_manifest=_name)


@pytest.fixture
def client(db_session, monkeypatch, tmp_path):
    monkeypatch.setenv("PLUGIN_ASSET_CACHE_DIR", str(tmp_path / "plugin-assets"))
    from api.routes.v1.plugins import router as plugins
    from features.workbench.api.workbench import router

    db_session.add(
        UserShadow(user_id="wbcost", username="WB", extra_data={"can_import_plugin": True})
    )
    db_session.commit()
    http = make_api_client(
        router, plugins, db_session=db_session, user=make_user("wbcost", "WB", email=""), monkeypatch=monkeypatch
    )
    for index in range(3):
        import_package(http, package(index))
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


def test_readable_key_resolves_only_its_installation(client, db_session, counted):
    from fastapi import HTTPException
    from features.workbench import catalog

    items = plugin_items(catalog.directory(db_session, "wbcost"))
    assert len(items) == 3
    counted.update(resolve=0, validate=0)
    for item in items:
        assert catalog.readable(db_session, "wbcost", item["applicationKey"]) == item
    assert counted == {"resolve": 3, "validate": 0}
    builtin = catalog.readable(db_session, "wbcost", "builtin:automation")
    assert builtin["applicationKey"] == "builtin:automation"
    with pytest.raises(HTTPException) as error:
        catalog.readable(db_session, "wbcost", items[0]["applicationKey"][:-1] + "x")
    assert error.value.status_code == 404
    assert counted["resolve"] == 3


def test_only_changed_contributions_are_revalidated(client, db_session, counted):
    from features.workbench.directory_revision import snapshot

    first, _ = snapshot(db_session, "wbcost")
    assert snapshot(db_session, "wbcost")[0] == first
    assert counted["validate"] == 3
    row = db_session.query(InstalledPlugin).filter(InstalledPlugin.slug == "wb-cost-1").one()
    ui = json.loads(json.dumps(row.ui_contributions))
    ui["contributes"]["applications"][0]["title"] = "Renamed"
    row.ui_contributions = ui
    flag_modified(row, "ui_contributions")
    db_session.commit()
    second, _ = snapshot(db_session, "wbcost")
    assert counted["validate"] == 4
    assert second["revision"] != first["revision"]
    items = plugin_items(second)
    assert {i["declaration"]["title"] for i in items} == {"Reports 0", "Renamed", "Reports 2"}
    # A caller changing its projection must not poison the memo behind it.
    items[0]["declaration"]["title"] = "mutated by a caller"
    third, _ = snapshot(db_session, "wbcost")
    assert "mutated by a caller" not in str(third)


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
