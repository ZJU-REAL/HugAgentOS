"""Changes are previewed and committed through the authenticated device API."""

import json

import pytest
from core.foundation.harness.capability_errors import CloudUnavailable
from fastapi import HTTPException
from features.desktop.api import desktop_capabilities as api
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import change_hints, change_sync, mcp_json
from features.desktop.capabilities.change_merge import revision
from features.desktop.capabilities.paths import mcp_json_path
from sqlalchemy import event
from sqlalchemy.engine import Engine
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill, skill_md
from tests.features.desktop.capabilities.test_desktop_capabilities_api import (  # noqa: F401
    USER,
    _iid,
    client,
    cloud,
)

API = "/v1/desktop/capabilities"
NEWS = "skill:local:news"
MD = skill_md("news", "Local")


def _publish_news(**extra_files):
    return publish_local_skill("news", body=MD, owner=USER, extra_files=extra_files).path


def _cloud_copy(monkeypatch, files, **fields):
    """Serve ``files`` as the editable cloud copy and record every request."""
    calls = []

    def request(state, method, kind, key, body=None):
        calls.append((method, key, body))
        current = body["files"] if body else files
        remote = {"key": key, "files": current, "revision": revision(current)}
        return {**remote, "exists": True, "can_edit": True, **fields}

    monkeypatch.setattr(change_sync, "cloud_request", request)
    return calls


def _preview(client, install_id=NEWS):
    response = client.post(f"{API}/changes/preview", json={"install_id": install_id})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _commit(client, preview, choices=None, **fields):
    body = {"preview_id": preview["preview_id"], "choices": choices or {}, **fields}
    return client.post(f"{API}/changes/commit", json=body)


def _skill_rows(client):
    response = client.get(f"{API}/installations?kind=skill")
    return {row["install_id"]: row for row in response.json()["data"]["items"]}


def test_commit_requires_resolution_and_rechecks_local_files(client, monkeypatch):
    folder = _publish_news(**{"query.json": "{}"})
    calls = _cloud_copy(monkeypatch, {"SKILL.md": MD.replace("Local", "Cloud")})
    preview = _preview(client)
    rows = {row["path"]: row for row in preview["changes"]}
    assert rows["SKILL.md"]["conflict"] and "query.json" in rows
    assert _commit(client, preview).status_code == 409
    folder.joinpath("query.json").write_text("changed during confirmation")
    choices = {name: {"side": "local"} for name in rows}
    assert _commit(client, preview, choices).status_code == 409
    assert [method for method, *_ in calls] == ["GET"]


def test_successful_upload_is_idempotent_and_next_preview_has_baseline(client, monkeypatch):
    folder = _publish_news(**{"query.json": "{}"})
    calls = _cloud_copy(monkeypatch, {}, exists=False)
    preview = _preview(client)
    saved = _commit(client, preview)
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["local_applied"]
    assert _commit(client, preview).json()["data"] == saved.json()["data"]
    uploads = [body["files"] for method, _, body in calls if method == "POST"]
    assert len(uploads) == 1 and "query.json" in uploads[0]
    folder.joinpath("query.json").write_text("updated")
    _cloud_copy(monkeypatch, {**uploads[0], "cloud.txt": "remote addition"})
    assert not any(row["conflict"] for row in _preview(client)["changes"])


def test_download_captures_baseline_and_cloud_choice_uses_fresh_directory(client, monkeypatch):
    client.post(f"{API}/sync")
    iid = _iid("market-x")
    _, _, original, path = change_sync.source(USER, iid)
    path.joinpath("a.py").write_text("local edit")
    _cloud_copy(monkeypatch, {**original, "cloud.txt": "cloud addition"})
    preview = _preview(client, iid)
    assert not any(row["conflict"] for row in preview["changes"])
    choices = {"a.py": {"side": "cloud"}, "cloud.txt": {"side": "local"}}
    saved = _commit(client, preview, choices)
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["local_applied"]
    assert change_sync.source(USER, iid)[2] == original
    assert change_sync.source(USER, iid)[3] != path
    assert path.joinpath("a.py").read_text() == "local edit"


def test_account_switch_after_http_never_applies_local(client, monkeypatch):
    folder = _publish_news()
    state = bridge_identity.get_state()
    _cloud_copy(monkeypatch, {}, exists=False)
    preview = change_sync.preview(USER, NEWS, state)

    def switched(state, method, kind, key, body=None):
        monkeypatch.setattr(bridge_identity, "get_state", lambda: {})
        return {"key": key, "files": body["files"], "revision": revision(body["files"])}

    monkeypatch.setattr(change_sync, "cloud_request", switched)
    with pytest.raises(CloudUnavailable):
        change_sync.commit(USER, preview["preview_id"], {}, state)
    assert folder.joinpath("SKILL.md").read_text() == MD


def test_local_connector_preserves_unknown_config_fields(client):
    mcp_json.upsert_local_server("custom", {"transport": "stdio", "command": "example"})
    path = mcp_json_path()
    raw = json.loads(path.read_text())
    raw["local"]["servers"]["custom"]["custom_log"] = {"path": "query.json"}
    path.write_text(json.dumps(raw))
    files = change_sync.source(USER, "mcp:local-json:custom")[2]
    assert json.loads(files["connector.json"])["custom_log"] == {"path": "query.json"}


def test_inaccessible_cloud_name_can_be_forked_without_reading_foreign_files(client, monkeypatch):
    _publish_news()
    posted = []

    def request(state, method, kind, key, body=None):
        if method == "GET":
            raise HTTPException(404)
        posted.append((key, body))
        return {"key": key, "files": body["files"], "revision": revision(body["files"])}

    monkeypatch.setattr(change_sync, "cloud_request", request)
    preview = _preview(client)
    assert not preview["can_edit"]
    assert all(row["cloud"] is None for row in preview["changes"])
    response = _commit(client, preview, fork_key="my-news")
    assert response.status_code == 200, response.text
    assert posted[0][0] == "my-news"
    assert posted[0][1]["create_only"]


def test_listing_rereads_only_packages_that_changed(client, monkeypatch):
    client.post(f"{API}/sync")
    iid = _iid("market-x")
    path = change_sync.source(USER, iid)[3]
    change_hints._package_revisions.clear()
    read = []
    real = change_sync.read_package
    monkeypatch.setattr(change_sync, "read_package", lambda p: read.append(p) or real(p))

    assert _skill_rows(client)[iid]["change_state"] == "synced" and path in read
    read.clear()
    assert _skill_rows(client)[iid]["change_state"] == "synced" and path not in read
    path.joinpath("a.py").write_text("local edit")
    assert _skill_rows(client)[iid]["change_state"] == "modified" and path in read


def test_listing_includes_a_skill_synced_while_it_is_being_built(client, monkeypatch):
    real = api._readiness_context

    def sync_meanwhile(user_id):
        context = real(user_id)
        publish_local_skill("late", owner=None)
        return context

    monkeypatch.setattr(api, "_readiness_context", sync_meanwhile)
    for kind in ("skill", "plugin"):
        assert client.get(f"{API}/installations?kind={kind}").status_code == 200
    assert _skill_rows(client)["skill:local:late"]["readiness"]["ready"]


def test_listing_queries_do_not_grow_with_the_number_of_skills(client, monkeypatch):
    # A background sync would add its own queries to the count.
    monkeypatch.setattr(
        "features.desktop.bridge.client.refresh_manifest_async", lambda force=False: None
    )

    def queries(count):
        for n in range(count):
            publish_local_skill(f"s{n}", owner=None)
        _skill_rows(client)
        seen = []
        listener = lambda *args: seen.append(args[2])  # noqa: E731
        event.listen(Engine, "before_cursor_execute", listener)
        try:
            items = _skill_rows(client)
        finally:
            event.remove(Engine, "before_cursor_execute", listener)
        return len(seen), len(items)

    few, items = queries(3)
    many, more_items = queries(30)
    assert more_items >= items + 27
    assert many == few
