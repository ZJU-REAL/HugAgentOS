"""Authenticated HTTP directory validators and revocation, isolated SQLite/PG fixture."""

import asyncio
from datetime import datetime, timezone
import time

import pytest
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from api.deps import require_config
from core.auth import backend, session
from core.config.settings import settings
from core.db import engine as db_engine
from core.db.models import UserShadow
from features.workbench import activity
from features.workbench.api import workbench_events
from features.workbench.api.workbench import router
from features.workbench import revocation_sweep
from tests.db_support import share_factory
from tests.features.workbench.workbench_plugin_support import freeze_datetime
from tests.http_support import make_api_client


@pytest.fixture()
def client(db_session, monkeypatch):
    monkeypatch.setattr(session, "_use_memory_store", lambda: True)
    monkeypatch.setattr(backend, "_auth_mode", lambda: "session")
    factory = sessionmaker(bind=db_session.get_bind())
    monkeypatch.setattr(workbench_events, "SessionLocal", factory)
    monkeypatch.setattr(revocation_sweep, "SessionLocal", factory)
    share_factory(monkeypatch, factory)
    session.process_state().MEMORY_SESSIONS.clear()
    for user in ["revision-alice", "revision-bob"]:
        db_session.add(UserShadow(user_id=user, user_center_id=user, username=user, extra_data={}))
    db_session.commit()
    tokens = {
        user: asyncio.run(session.create_session({"user_id": user}))
        for user in ["revision-alice", "revision-bob"]
    }
    with make_api_client(router, db_session=db_session, overrides={require_config: lambda: None}) as http:
        http.cookies.set(settings.session.cookie_name, tokens["revision-alice"])
        yield http, tokens
    session.process_state().MEMORY_SESSIONS.clear()


def test_directory_validator_is_private_and_identity_bound(client):
    http, tokens = client
    first = http.get("/v1/workbench/catalog")
    assert first.status_code == 200
    assert first.headers["cache-control"] == "private, no-cache"
    etag = first.headers["etag"]
    assert http.get("/v1/workbench/catalog", headers={"If-None-Match": etag}).status_code == 304
    assert http.get("/v1/workbench/catalog", headers={"If-None-Match": "W/" + etag}).status_code == 304
    http.cookies.set(settings.session.cookie_name, tokens["revision-bob"])
    bob = http.get("/v1/workbench/catalog", headers={"If-None-Match": etag})
    assert bob.status_code == 200 and bob.headers["etag"] != etag


def test_events_only_publish_revision_and_recheck_projection(client):
    http, _ = client
    first = http.get("/v1/workbench/catalog").json()["data"]
    notice = http.get("/v1/workbench/catalog/events")
    assert notice.status_code == 200
    assert set(notice.json()["data"]) == {"revision", "scope"}
    assert notice.json()["data"]["revision"] == first["revision"]
    created = http.post(
        "/v1/workbench/admin/external-applications",
        json={
            "declaration": {
                "schemaVersion": "1.0.0",
                "id": "revision_report",
                "title": "Reports",
                "target": {"kind": "external", "mode": "browser", "url": "https://reports.example.org"},
            },
            "enabled": True,
        },
    )
    assert created.status_code == 200
    changed = http.get("/v1/workbench/catalog/events?revision=" + first["revision"])
    assert changed.status_code == 200
    assert changed.json()["data"]["revision"] != first["revision"]
    assert "Reports" not in changed.text
    assert (
        http.get("/v1/workbench/catalog", headers={"If-None-Match": '"' + first["revision"] + '"'}).status_code
        == 200
    )


def test_revoked_cookie_cannot_resume_notifications(client):
    http, tokens = client
    assert http.get("/v1/workbench/catalog/events").status_code == 200
    assert asyncio.run(session.revoke_session(tokens["revision-alice"])) is True
    assert http.get("/v1/workbench/catalog/events").status_code == 401
    assert http.get("/v1/workbench/catalog").status_code == 401


def test_notifications_timeout_and_reject_unbounded_revision(client, monkeypatch):
    http, _ = client
    revision = http.get("/v1/workbench/catalog").json()["data"]["revision"]
    monkeypatch.setattr(workbench_events, "WAIT_SECONDS", 0)
    assert http.get("/v1/workbench/catalog/events?revision=" + revision).status_code == 204
    assert http.get("/v1/workbench/catalog/events?revision=" + "a" * 65).status_code == 422
    assert http.get("/v1/workbench/catalog/events?revision=secret-token").status_code == 422


def test_desktop_checks_return_immediately(client):
    http, _ = client
    revision = http.get("/v1/workbench/catalog").json()["data"]["revision"]
    started = time.monotonic()
    assert http.get(f"/v1/workbench/catalog/events?revision={revision}&wait=0").status_code == 204
    assert time.monotonic() - started < 5
    changed = http.get("/v1/workbench/catalog/events?revision=" + "0" * 64 + "&wait=0")
    assert changed.status_code == 200 and changed.json()["data"]["revision"] == revision
    assert http.get(f"/v1/workbench/catalog/events?revision={revision}&wait=26").status_code == 422
    assert http.get(f"/v1/workbench/catalog/events?revision={revision}&wait=-1").status_code == 422


def test_passive_notifications_do_not_keep_an_idle_session_alive(client, monkeypatch):
    http, _ = client
    clock = freeze_datetime(monkeypatch, session, datetime.now(timezone.utc))
    token = asyncio.run(session.create_session({"user_id": "revision-alice"}, ttl_seconds=60))
    http.cookies.set(settings.session.cookie_name, token)
    clock.advance(50)
    assert http.get("/v1/workbench/catalog/events").status_code == 200
    clock.advance(20)
    assert http.get("/v1/workbench/catalog").status_code == 401


def test_directory_notifications_never_write_or_reconcile(client, db_session):
    http, _ = client
    # Initialize the authenticated directory/origin before observing the idle read.
    http.get("/v1/workbench/catalog")
    writes = []

    def observe(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE"}:
            writes.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", observe)
    try:
        assert http.get("/v1/workbench/catalog/events").status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert writes == []


def test_revocation_sweep_discovers_owners_without_live_workers(client):
    with db_engine.SessionLocal() as db:
        activity.save(
            db,
            "revision-alice",
            {"instances": {}, "grants": {}, "badges": {}, "notifications": [], "background": {}},
        )
    assert revocation_sweep.owners("", 1) == ["revision-alice"]
    assert revocation_sweep.owners("revision-alice", 1) == []
