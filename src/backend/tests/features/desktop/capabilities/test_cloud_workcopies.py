import json

import pytest
from api.routes.v1 import me_capabilities
from core.capabilities.skills import cache_refresh
from core.foundation.db.models import AdminMcpServer, AdminSkill, ContentBlock, InstalledPlugin
from core.ontology import build_validator
from fastapi import HTTPException
from features.desktop.capabilities.change_merge import revision
from features.desktop.capability import configs, security, service
from features.desktop.capability import workcopies as copies


@pytest.fixture
def cloud(index_db, monkeypatch):
    engine = index_db.kw["bind"]
    for model in (AdminSkill, AdminMcpServer, InstalledPlugin):
        model.__table__.create(engine, checkfirst=True)
    monkeypatch.setattr(copies, "SessionLocal", index_db)
    monkeypatch.setattr(me_capabilities, "_require_flag", lambda *a: None)
    monkeypatch.setattr(cache_refresh, "refresh_skill_caches", lambda: None)
    return index_db


def _add(cloud, row):
    with cloud() as db:
        db.add(row)
        db.commit()


def _skill(skill_id, content, owner):
    return AdminSkill(
        skill_id=skill_id,
        display_name=skill_id,
        description=skill_id,
        skill_content=content,
        owner_user_id=owner,
    )


def _create(kind, key, files, request, **fields):
    body = {"files": files, "request_id": request * 32, "create_only": True, **fields}
    return copies.commit("user", kind, key, body)


def _update(kind, key, files, request, before):
    body = {
        "files": files,
        "request_id": request * 32,
        "expected_revision": before["revision"],
        "expected_model_version": before.get("model_version"),
    }
    return copies.commit("user", kind, key, body)


def _rejected(status, call, *args, **kwargs):
    with pytest.raises(HTTPException) as error:
        call(*args, **kwargs)
    assert error.value.status_code == status


def test_full_plugin_files_saved_with_receipt_and_cas(cloud):
    files = {"plugin.json": '{"name":"Example"}', "query.json": "{}", "run.log": "log"}
    saved = _create("plugin", "example", files, "a")
    assert saved["files"] == files
    assert not saved["applied"]
    assert _create("plugin", "example", files, "a") == saved
    assert copies.snapshot("user", "plugin", "example")["files"] == files
    _rejected(409, _update, "plugin", "example", files, "b", {"revision": revision({})})
    _update("plugin", "example", {**files, "query.json": "changed"}, "c", saved)
    with cloud() as db:
        rows = db.query(ContentBlock).filter(ContentBlock.id.like("cap-cloud-%")).all()
        assert all("files" not in row.payload for row in rows)
        # The current copy and one small receipt per commit; no second copy of the files.
        assert (
            sorted(row.id.split(":")[0] for row in rows)
            == ["cap-cloud-copy"] + ["cap-cloud-receipt"] * 2
        )
        assert all(
            "encrypted" not in row.payload for row in rows if row.id.startswith("cap-cloud-receipt")
        )


def test_receipt_written_with_its_files_still_replays(cloud):
    files = {"plugin.json": '{"name":"Example"}'}
    saved = _create("plugin", "example", files, "a")
    with cloud() as db:
        row = db.query(ContentBlock).filter(ContentBlock.id.like("cap-cloud-receipt:%")).one()
        row.payload = {
            "request_hash": row.payload["request_hash"],
            "encrypted": copies.encrypt_secret(json.dumps({**saved, "applied": "old"})),
        }
        db.commit()
    assert _create("plugin", "example", files, "a")["applied"] == "old"


def test_connector_address_is_checked_before_locking_and_not_on_replay(cloud, monkeypatch):
    from core.capabilities.mcp import cache_refresh as mcp_caches
    from core.capabilities.mcp import network

    checked = []

    async def validate(url, **kwargs):
        with (
            cloud() as db
        ):  # fails with "database is locked" when the commit already holds its lock
            db.execute(copies.text("PRAGMA busy_timeout=0"))
            db.execute(copies.text("BEGIN IMMEDIATE"))
            db.rollback()
        checked.append(url)
        if "bad" in url:
            raise ValueError("unsafe address")

    monkeypatch.setattr(network, "validate_remote_mcp_url", validate)
    monkeypatch.setattr(mcp_caches, "refresh_mcp_caches", lambda: None)
    files = {"connector.json": json.dumps({"transport": "sse", "url": "https://ok.example/sse"})}
    saved = _create("mcp", "remote", files, "a")
    assert saved["applied"] and _create("mcp", "remote", files, "a") == saved
    assert checked == ["https://ok.example/sse"]
    bad = {"connector.json": json.dumps({"transport": "sse", "url": "https://bad.example/sse"})}
    _rejected(422, _create, "mcp", "other", bad, "b")
    # A refused edit reports the conflict, as before, not the address.
    _rejected(409, _create, "mcp", "remote", bad, "c")


def test_deleted_users_copies_are_removed(cloud):
    files = {"plugin.json": '{"name":"Example"}'}
    _create("plugin", "example", files, "a")
    copies.commit(
        "other", "plugin", "example", {"files": files, "request_id": "a" * 32, "create_only": True}
    )
    _add(
        cloud, InstalledPlugin(install_id="old@user", slug="old", name="Old", owner_user_id="user")
    )
    _add(
        cloud,
        ContentBlock(
            id=copies.record_id("cap-cloud-copy:", "user", "plugin", "old@user"),
            payload={"encrypted": "x"},
        ),
    )
    with cloud() as db:
        copies.remove_user_records(db, "user")
        db.commit()
        left = db.query(ContentBlock).filter(ContentBlock.id.like("cap-cloud-%")).all()
        assert {row.payload["owner"] for row in left} == {"other"} and len(left) == 2


@pytest.mark.parametrize("owner", [None, "other"], ids=["unlisted-global", "foreign-private"])
def test_unauthorized_skill_not_readable_or_writable(cloud, monkeypatch, owner):
    _add(cloud, _skill("hidden", "restricted", owner))
    monkeypatch.setattr(service, "build_user_skill_manifest", lambda *a, **k: {"skills": []})
    _rejected(404, copies.snapshot, "user", "skill", "hidden")
    with pytest.raises(HTTPException):
        _create("skill", "hidden", {}, "a")


def test_shared_connector_requires_current_authorization(cloud, monkeypatch):
    url = "https://mcp.example/mcp"
    _add(
        cloud,
        AdminMcpServer(
            server_id="shared",
            display_name="Shared",
            description="",
            transport="streamable_http",
            url=url,
        ),
    )
    allowed = ["shared"]
    monkeypatch.setattr(
        configs, "_user_capability_configs", lambda user, *, use_cache: (allowed, allowed, {})
    )
    saved = copies.snapshot("user", "mcp", "shared")
    assert url in saved["files"]["connector.json"] and not saved["can_edit"]
    allowed.clear()
    _rejected(404, copies.snapshot, "user", "mcp", "shared")


def test_secret_ack_required_and_idempotency_payload_fixed(cloud):
    files = {"plugin.json": '{"token": "example"}'}
    _rejected(409, _create, "plugin", "example", files, "a")
    _create("plugin", "example", files, "a", acknowledge_sensitive=True)
    changed = {"plugin.json": "{}"}
    _rejected(409, _create, "plugin", "example", changed, "a", acknowledge_sensitive=True)


def test_cloud_routes_keep_known_credentials_on_cloud(cloud, monkeypatch, capability_client):
    secret = "server-secret-value-123"
    monkeypatch.setattr(security, "_known_cloud_secrets", lambda *a, **k: {secret})
    _add(cloud, _skill("secret", secret, "user"))
    body = {
        "files": {"plugin.json": '{"name":"' + secret + '"}'},
        "request_id": "d" * 32,
        "create_only": True,
        "acknowledge_sensitive": True,
    }
    with capability_client("user") as client:
        copies_url = "/v1/desktop/capability/workcopies"
        assert client.get(f"{copies_url}/skill/secret").status_code == 422
        assert client.post(f"{copies_url}/plugin/new", json=body).status_code == 422
    assert not copies.snapshot("user", "plugin", "new")["exists"]


def test_skill_submission_preserves_all_files_and_checks_model_changes(cloud, monkeypatch):
    validations = []
    monkeypatch.setattr(
        build_validator, "ensure_ontology_build_valid", lambda *a, **k: validations.append(k)
    )
    files = {
        "SKILL.md": "---\nname: news\ndescription: News\n---\nInstructions",
        "query.json": "{}",
        "run.log": "complete log",
    }
    assert _create("skill", "news", files, "e")["applied"]
    assert validations[0]["asset_type"] == "skill"
    before = copies.snapshot("user", "skill", "news")
    with cloud() as db:
        row = db.get(AdminSkill, "news")
        assert row.extra_files == {"query.json": "{}", "run.log": "complete log"}
        row.description = "Concurrent metadata edit"
        db.commit()
    _rejected(409, _update, "skill", "news", files, "f", before)


def test_pending_plugin_update_preserves_previous_active_package(cloud):
    key = "example@user"
    _add(
        cloud,
        InstalledPlugin(install_id=key, slug="example", name="Example", owner_user_id="user"),
    )
    first = copies.snapshot("user", "plugin", key)
    active_files = {**first["files"], "query.json": "ordinary result", "run.log": "all logs"}
    assert _update("plugin", key, active_files, "a", first)["applied"]
    definition = {**json.loads(active_files["plugin.json"]), "hooks": {"new": "hook"}}
    pending = {**active_files, "plugin.json": json.dumps(definition)}
    second = copies.snapshot("user", "plugin", key)
    assert not _update("plugin", key, pending, "b", second)["applied"]
    with cloud() as db:
        row = db.get(InstalledPlugin, key)
        assert copies.active_plugin_files(db, "user", row) == active_files
