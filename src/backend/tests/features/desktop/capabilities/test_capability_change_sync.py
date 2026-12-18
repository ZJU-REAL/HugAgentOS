"""Changes are previewed and committed through the authenticated device API."""
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import skill_publication

import os
from pathlib import Path
from tests.features.desktop.capabilities.test_desktop_capabilities_api import cloud as cloud
from tests.features.desktop.capabilities.test_desktop_capabilities_api import client


def _publish_news(folder):
    """Explicitly publish a local installation; directory scanning is not installation."""
    from features.desktop.capabilities import skills, registry, store
    from core.capabilities.manifest_protocol import skill_content_hash
    from tests.features.desktop.capabilities.test_desktop_capabilities_api import USER

    files = {file.name: file.read_text() for file in folder.iterdir()}
    skill_publication.publish_local_skill(
        "news",
        files=files,
        content_hash=skill_content_hash(
            files["SKILL.md"], {k: v for k, v in files.items() if k != "SKILL.md"}
        ),
        owner_user_id=USER,
    )
    inst = registry.get("skill:local:news")
    return store.get("skill", "local", "news", inst.resolved_revision).path


def test_preview_includes_query_output_and_marks_file_conflict(client, monkeypatch):
    from features.desktop.capabilities import change_sync
    from features.desktop.capabilities.change_merge import revision

    folder = Path(os.environ["HUGAGENT_CAPS_ROOT"]) / "skills" / "news"
    folder.mkdir(parents=True)
    md = "---\nname: news\ndescription: News\n---\nLocal"
    folder.joinpath("SKILL.md").write_text(md)
    folder.joinpath("query.json").write_text("{}")
    folder = _publish_news(folder)
    cloud = {"SKILL.md": md.replace("Local", "Cloud")}
    monkeypatch.setattr(
        change_sync,
        "cloud_request",
        lambda *a, **kw: {
            "files": cloud,
            "revision": revision(cloud),
            "exists": True,
            "can_edit": True,
        },
    )
    response = client.post(
        "/v1/desktop/capabilities/changes/preview", json={"install_id": "skill:local:news"}
    )
    assert response.status_code == 200
    rows = {row["path"]: row for row in response.json()["data"]["changes"]}
    assert rows["SKILL.md"]["conflict"]
    assert "query.json" in rows


def test_commit_requires_resolution_and_rechecks_local_files(client, monkeypatch):
    from features.desktop.capabilities import change_sync
    from features.desktop.capabilities.change_merge import revision

    folder = Path(os.environ["HUGAGENT_CAPS_ROOT"]) / "skills" / "news"
    folder.mkdir(parents=True)
    md = "---\nname: news\ndescription: News\n---\nLocal"
    folder.joinpath("SKILL.md").write_text(md)
    folder = _publish_news(folder)
    cloud = {"SKILL.md": md.replace("Local", "Cloud")}
    calls = []

    def request(state, method, kind, key, body=None):
        calls.append(method)
        return {"files": cloud, "revision": revision(cloud), "exists": True, "can_edit": True}

    monkeypatch.setattr(change_sync, "cloud_request", request)
    preview = client.post(
        "/v1/desktop/capabilities/changes/preview", json={"install_id": "skill:local:news"}
    ).json()["data"]
    response = client.post(
        "/v1/desktop/capabilities/changes/commit",
        json={"preview_id": preview["preview_id"], "choices": {}},
    )
    assert response.status_code == 409
    folder.joinpath("query.json").write_text("changed during confirmation")
    response = client.post(
        "/v1/desktop/capabilities/changes/commit",
        json={"preview_id": preview["preview_id"], "choices": {"SKILL.md": {"side": "local"}}},
    )
    assert response.status_code == 409
    assert calls == ["GET"]


def test_successful_upload_is_idempotent_and_next_preview_has_baseline(client, monkeypatch):
    from features.desktop.capabilities import change_sync
    from features.desktop.capabilities.change_merge import revision

    folder = Path(os.environ["HUGAGENT_CAPS_ROOT"]) / "skills" / "news"
    folder.mkdir(parents=True)
    folder.joinpath("SKILL.md").write_text("---\nname: news\ndescription: News\n---\nLocal")
    folder.joinpath("query.json").write_text("{}")
    folder = _publish_news(folder)
    remote = {"files": {}, "exists": False, "can_edit": True}
    calls = []

    def request(state, method, kind, key, body=None):
        if method == "POST":
            calls.append(body)
            remote.update(files=body["files"], exists=True, key=key)
        return {**remote, "revision": revision(remote["files"])}

    monkeypatch.setattr(change_sync, "cloud_request", request)
    preview = client.post(
        "/v1/desktop/capabilities/changes/preview", json={"install_id": "skill:local:news"}
    ).json()["data"]
    body = {"preview_id": preview["preview_id"], "choices": {}}
    saved = client.post("/v1/desktop/capabilities/changes/commit", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["local_applied"]
    assert (
        client.post("/v1/desktop/capabilities/changes/commit", json=body).json()["data"]
        == saved.json()["data"]
    )
    assert len(calls) == 1
    assert "query.json" in remote["files"]
    folder.joinpath("query.json").write_text("updated")
    remote["files"] = {**remote["files"], "cloud.txt": "remote addition"}
    preview2 = client.post(
        "/v1/desktop/capabilities/changes/preview", json={"install_id": "skill:local:news"}
    ).json()["data"]
    assert not any(row["conflict"] for row in preview2["changes"])


def test_download_captures_baseline_and_cloud_choice_uses_fresh_directory(client, monkeypatch):
    from tests.features.desktop.capabilities.test_desktop_capabilities_api import _iid, USER
    from features.desktop.capabilities import change_sync
    from features.desktop.capabilities.change_merge import revision

    client.post("/v1/desktop/capabilities/sync")
    iid = _iid("market-x")
    _, _, original, path = change_sync.source(USER, iid)
    path.joinpath("a.py").write_text("local edit")
    remote = {**original, "cloud.txt": "cloud addition"}

    def request(state, method, kind, key, body=None):
        return {
            "key": key,
            "files": body["files"] if body else remote,
            "revision": revision(body["files"] if body else remote),
            "exists": True,
            "can_edit": True,
        }

    monkeypatch.setattr(change_sync, "cloud_request", request)
    preview = client.post(
        "/v1/desktop/capabilities/changes/preview", json={"install_id": iid}
    ).json()["data"]
    assert not any(row["conflict"] for row in preview["changes"])
    saved = client.post(
        "/v1/desktop/capabilities/changes/commit",
        json={
            "preview_id": preview["preview_id"],
            "choices": {"a.py": {"side": "cloud"}, "cloud.txt": {"side": "local"}},
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["local_applied"]
    assert change_sync.source(USER, iid)[2] == original
    assert change_sync.source(USER, iid)[3] != path
    assert path.joinpath("a.py").read_text() == "local edit"


def test_account_switch_after_http_never_applies_local(client, monkeypatch):
    import pytest
    from features.desktop.capabilities import change_sync
    from features.desktop.capabilities.change_merge import revision
    from core.harness.capability_errors import CloudUnavailable
    from features.desktop.bridge import client as bridge
    from tests.features.desktop.capabilities.test_desktop_capabilities_api import USER

    folder = Path(os.environ["HUGAGENT_CAPS_ROOT"]) / "skills" / "news"
    folder.mkdir(parents=True)
    folder.joinpath("SKILL.md").write_text("---\nname: news\ndescription: News\n---\nLocal")
    folder = _publish_news(folder)
    state = bridge_identity.get_state()
    monkeypatch.setattr(
        change_sync,
        "cloud_request",
        lambda *a, **k: {"files": {}, "revision": revision({}), "exists": False, "can_edit": True},
    )
    preview = change_sync.preview(USER, "skill:local:news", state)

    def switched(state, method, kind, key, body=None):
        monkeypatch.setattr(bridge_identity, 'get_state', lambda: {})
        return {"key": key, "files": body["files"], "revision": revision(body["files"])}

    monkeypatch.setattr(change_sync, "cloud_request", switched)
    before = folder.joinpath("SKILL.md").read_text()
    with pytest.raises(CloudUnavailable):
        change_sync.commit(USER, preview["preview_id"], {}, state)
    assert folder.joinpath("SKILL.md").read_text() == before


def test_local_connector_preserves_unknown_config_fields(client):
    from features.desktop.capabilities import change_sync, mcp_json
    from features.desktop.capabilities.paths import mcp_json_path
    from tests.features.desktop.capabilities.test_desktop_capabilities_api import USER
    import json

    mcp_json.upsert_local_server("custom", {"transport": "stdio", "command": "example"})
    path = mcp_json_path()
    raw = json.loads(path.read_text())
    raw["local"]["servers"]["custom"]["custom_log"] = {"path": "query.json"}
    path.write_text(json.dumps(raw))
    files = change_sync.source(USER, "mcp:local-json:custom")[2]
    assert json.loads(files["connector.json"])["custom_log"] == {"path": "query.json"}


def test_inaccessible_cloud_name_can_be_forked_without_reading_foreign_files(client, monkeypatch):
    from fastapi import HTTPException
    from features.desktop.capabilities import change_sync
    from features.desktop.capabilities.change_merge import revision

    folder = Path(os.environ["HUGAGENT_CAPS_ROOT"]) / "skills" / "news"
    folder.mkdir(parents=True)
    folder.joinpath("SKILL.md").write_text("---\nname: news\ndescription: News\n---\nLocal")
    folder = _publish_news(folder)
    posted = []

    def request(state, method, kind, key, body=None):
        if method == "GET":
            raise HTTPException(404)
        posted.append((key, body))
        return {"key": key, "files": body["files"], "revision": revision(body["files"])}

    monkeypatch.setattr(change_sync, "cloud_request", request)
    preview = client.post(
        "/v1/desktop/capabilities/changes/preview", json={"install_id": "skill:local:news"}
    ).json()["data"]
    assert not preview["can_edit"]
    assert all(row["cloud"] is None for row in preview["changes"])
    response = client.post(
        "/v1/desktop/capabilities/changes/commit",
        json={"preview_id": preview["preview_id"], "choices": {}, "fork_key": "my-news"},
    )
    assert response.status_code == 200, response.text
    assert posted[0][0] == "my-news"
    assert posted[0][1]["create_only"]


def test_listing_reads_a_baseline_revision_without_redecrypting_unchanged_rows(client, monkeypatch):
    from features.desktop.capabilities import change_hints, change_sync

    key = change_sync._key("cap-change-base:", "user", "profile", "skill:local:news")
    assert change_hints._base_revision(key) is None
    change_sync._save(key, {"files": {"SKILL.md": "a"}, "revision": "rev-1", "cloud_key": "news"})

    decrypted = []
    real = change_sync.decrypt_secret
    monkeypatch.setattr(change_sync, "decrypt_secret", lambda t: decrypted.append(1) or real(t))

    assert change_hints._base_revision(key) == "rev-1"
    assert change_hints._base_revision(key) == "rev-1"
    assert len(decrypted) == 1

    change_sync._save(key, {"files": {"SKILL.md": "b"}, "revision": "rev-2", "cloud_key": "news"})
    assert change_hints._base_revision(key) == change_sync._read(key)["revision"] == "rev-2"


def test_listing_rereads_only_packages_that_changed(client, monkeypatch):
    from tests.features.desktop.capabilities.test_desktop_capabilities_api import _iid, USER
    from features.desktop.capabilities import change_hints, change_sync

    client.post("/v1/desktop/capabilities/sync")
    iid = _iid("market-x")
    path = change_sync.source(USER, iid)[3]
    change_hints._package_revisions.clear()
    read = []
    real = change_sync.read_package
    monkeypatch.setattr(change_sync, "read_package", lambda p: read.append(p) or real(p))

    def state():
        response = client.get("/v1/desktop/capabilities/installations?kind=skill")
        return {row["install_id"]: row["change_state"] for row in response.json()["data"]["items"]}[iid]

    assert state() == "synced" and path in read
    read.clear()
    assert state() == "synced" and path not in read
    path.joinpath("a.py").write_text("local edit")
    assert state() == "modified" and path in read


def test_listing_includes_a_skill_synced_while_it_is_being_built(client, monkeypatch):
    from core.capabilities.manifest_protocol import skill_content_hash
    from features.desktop.api import desktop_capabilities as api

    real = api._readiness_context

    def sync_meanwhile(user_id):
        context = real(user_id)
        md = "---\nname: late\ndescription: d\n---\nBody"
        skill_publication.publish_local_skill("late", files={"SKILL.md": md}, content_hash=skill_content_hash(md, {}))
        return context

    monkeypatch.setattr(api, "_readiness_context", sync_meanwhile)
    for kind in ("skill", "plugin"):
        assert client.get(f"/v1/desktop/capabilities/installations?kind={kind}").status_code == 200
    rows = client.get("/v1/desktop/capabilities/installations?kind=skill").json()["data"]["items"]
    assert next(row for row in rows if row["install_id"] == "skill:local:late")["readiness"]["ready"]


def test_listing_queries_do_not_grow_with_the_number_of_skills(client, monkeypatch):
    """Every row used to be fetched again, on its own session, for each item and check."""
    from sqlalchemy import event
    from sqlalchemy.engine import Engine
    # A background sync would add its own queries to the count.
    monkeypatch.setattr("features.desktop.bridge.client.refresh_manifest_async", lambda force=False: None)
    from core.capabilities.manifest_protocol import skill_content_hash

    def publish(count):
        for n in range(count):
            md = f"---\nname: s{n}\ndescription: d\n---\nBody {n}"
            skill_publication.publish_local_skill(f"s{n}", files={"SKILL.md": md}, content_hash=skill_content_hash(md, {}))

    def queries():
        seen = []
        listener = lambda *args: seen.append(args[2])  # noqa: E731
        event.listen(Engine, "before_cursor_execute", listener)
        try:
            items = client.get("/v1/desktop/capabilities/installations?kind=skill").json()["data"]["items"]
        finally:
            event.remove(Engine, "before_cursor_execute", listener)
        return len(seen), len(items)

    publish(3)
    queries()
    few, items = queries()
    publish(30)
    queries()
    many, more_items = queries()
    assert more_items >= items + 27
    assert many == few
