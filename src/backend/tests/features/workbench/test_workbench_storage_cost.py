"""Slow storage, idle pages and routine reads do not cost the other users of the workbench."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from core.foundation.db.models import Artifact, ContentBlock, UserShadow
from core.workspace.files.storage import get_storage
from core.foundation.infra.ephemeral import LocalEphemeralState
from core.foundation.infra.time import utc_now
from features.workbench import diagnostics, directory_revision, plugin_revisions, revocation_sweep
from features.workbench.api import workbench_events
from features.workbench.migration import apply, inventory, rollback
from tests.features.workbench.test_workbench_capability_routes import HOST, approved, save
from tests.features.workbench.test_workbench_plugin_routes import client  # noqa: F401
from tests.features.workbench.workbench_plugin_support import use_own_sessions


def _files(db):
    return [row.filename for row in db.query(Artifact).filter(Artifact.deleted_at.is_(None))]


def test_file_is_uploaded_before_the_lock_and_removed_when_not_saved(client, db_session, monkeypatch):  # noqa: F811
    endpoint, data = approved(client, ["file.save"])
    storage, order, removed = get_storage(), [], []
    from features.workbench.api import workbench_capabilities as api

    upload, delete, lock = storage.upload_bytes, storage.delete, api.runtime
    monkeypatch.setattr(storage, "upload_bytes", lambda *a, **k: order.append("upload") or upload(*a, **k))
    monkeypatch.setattr(storage, "delete", lambda key: removed.append(key) or delete(key))
    monkeypatch.setattr(api, "runtime", lambda *a: order.append("lock") or lock(*a))
    saved = save(client, endpoint, data, "kept.txt")
    assert saved.status_code == 200, saved.text
    assert order == ["upload", "lock"] and removed == []
    file_id = saved.json()["data"]["fileId"]
    row = db_session.get(Artifact, file_id)
    assert (row.extra_data, row.size_bytes, row.mime_type) == ({"source": "workbench"}, 21, "text/plain")
    assert storage.download_bytes(row.storage_key) == b"Real isolated content"

    # A name that is taken is refused before anything is uploaded.
    assert save(client, endpoint, data, "kept.txt").status_code == 409
    assert order == ["upload", "lock"]

    def revoked_meanwhile(db, user_id):
        lock(db, user_id)
        for approval in db.query(ContentBlock).filter(ContentBlock.id.startswith("workbench_approval:")):
            approval.payload = {**approval.payload, "revoked": True}
        db.flush()

    monkeypatch.setattr(api, "runtime", revoked_meanwhile)
    assert save(client, endpoint, data, "refused.txt").status_code == 403
    assert len(removed) == 1 and not storage.exists(removed[0])
    db_session.expire_all()
    assert _files(db_session) == ["kept.txt"]


def test_download_holds_no_transaction(client, db_session, monkeypatch):  # noqa: F811
    endpoint, data = approved(client, ["file.save"])
    file_id = save(client, endpoint, data).json()["data"]["fileId"]
    assert client.post(endpoint + "/files/resource", headers=HOST, json={**data, "fileId": file_id}).status_code == 200
    storage, open_transactions = get_storage(), []
    download = storage.download

    def observed(*args):
        open_transactions.append(db_session.in_transaction())
        return download(*args)

    monkeypatch.setattr(storage, "download", observed)
    response = client.get(
        endpoint + "/files/" + file_id,
        headers={**HOST, "X-Workbench-Approval": data["approvalId"]},
        params={k: data[k] for k in ("revision", "instanceId")},
    )
    assert response.content == b"Real isolated content"
    assert open_transactions == [False]


def test_directory_reads_do_not_push_out_failures(client, db_session, monkeypatch):  # noqa: F811
    monkeypatch.setattr(diagnostics, "_directory_reads", type(diagnostics._directory_reads)(maxlen=1000))
    failed = client.post("/v1/workbench/applications/external:absent/launch", json={})
    diagnostic = failed.json()["detail"]["diagnosticId"]
    for _ in range(3):
        assert client.get("/v1/workbench/catalog").status_code == 200
    stored = db_session.query(ContentBlock).filter(ContentBlock.id.startswith(diagnostics.PREFIX)).all()
    assert [row.id for row in stored] == [diagnostics.PREFIX + diagnostic]
    metrics = diagnostics.metrics(db_session)
    assert len(metrics["directoryDurationMs"]) == 3
    assert {"event": "directory", "code": "ok", "count": 3} in metrics["events"]
    diagnostics.record(db_session, "u", "directory", "launch_failed")
    assert len(diagnostics.recent(db_session)) == 2


def _wait(client, monkeypatch, *, seconds, on_check=lambda n: None):  # noqa: F811
    """One long poll on a clock the test drives; returns (response, full checks made)."""
    clock, checks, full = [1000.0], [0], []
    snapshot = workbench_events.snapshot

    async def sleep(delay):
        clock[0] += delay
        checks[0] += 1
        on_check(checks[0])

    timer = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(workbench_events, "time", timer)
    monkeypatch.setattr(directory_revision, "time", timer)
    monkeypatch.setattr(workbench_events, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(workbench_events, "snapshot", lambda *a: full.append(clock[0]) or snapshot(*a))
    revision = client.get("/v1/workbench/catalog").json()["data"]["revision"]
    response = client.get(f"/v1/workbench/catalog/events?revision={revision}&wait={seconds}")
    return response, full


@pytest.fixture
def waiting(client, db_session, monkeypatch):  # noqa: F811
    use_own_sessions(client, db_session, monkeypatch)
    from sqlalchemy.orm import sessionmaker

    sessions = sessionmaker(bind=db_session.get_bind())
    monkeypatch.setattr(workbench_events, "SessionLocal", sessions)

    async def signed_in(request, authorization):
        return SimpleNamespace(user_id="wb07")

    monkeypatch.setattr(workbench_events, "get_current_user", signed_in)
    directory_revision._observed.clear()
    yield client, sessions
    directory_revision._observed.clear()


def test_waiting_page_resolves_the_directory_every_ten_seconds_only(waiting, monkeypatch):
    http, _ = waiting
    response, full = _wait(http, monkeypatch, seconds=24)
    assert response.status_code == 204
    assert [at - full[0] for at in full] == [0, 10, 20]


def test_waiting_page_sees_an_account_change_at_the_next_check(waiting, monkeypatch):
    http, sessions = waiting

    def write(check):
        if check == 2:
            with sessions() as db:
                db.query(UserShadow).one().extra_data = {"allowed_apps": []}
                db.commit()

    response, full = _wait(http, monkeypatch, seconds=24, on_check=write)
    assert response.status_code == 200 and set(response.json()["data"]) == {"revision", "scope"}
    assert [at - full[0] for at in full] == [0, 4]


def test_change_token_follows_policy_and_external_links(waiting, monkeypatch):
    _, sessions = waiting
    monkeypatch.setattr(directory_revision, "_TOKEN_SECONDS", 0)
    seen = []
    with sessions() as db:
        seen.append(directory_revision.change_token(db))
        assert directory_revision.change_token(db) == seen[-1]
        for row_id in ("workbench_policy", "workbench_external:a", "workbench_external_auth:external:a"):
            db.add(ContentBlock(id=row_id, payload={"revision": 1}))
            db.commit()
            seen.append(directory_revision.change_token(db))
        db.get(ContentBlock, "workbench_policy").payload = {"revision": 2}
        db.commit()
        seen.append(directory_revision.change_token(db))
        db.add(ContentBlock(id="workbench_diagnostic:x", payload={}))
        db.commit()
        assert directory_revision.change_token(db) == seen[-1]
    assert len(set(seen)) == 5


@pytest.mark.asyncio
async def test_workers_continue_one_sweep_instead_of_repeating_it(monkeypatch):
    state, users, done = LocalEphemeralState(), [f"u{i}" for i in range(5)], []
    monkeypatch.setattr(revocation_sweep, "coordination_required", lambda: True)
    monkeypatch.setattr(revocation_sweep, "get_ephemeral_state", lambda: state)
    monkeypatch.setattr(revocation_sweep, "owners", lambda after, n: [u for u in users if u > after][:n])

    async def reconcile(user_id):
        done.append(user_id)
        # Another worker that ticks meanwhile leaves this batch alone.
        assert await revocation_sweep.sweep("mine", 2) == "mine"

    monkeypatch.setattr(revocation_sweep, "reconcile_owner", reconcile)
    first = second = ""
    first = await revocation_sweep.sweep(first, 2)
    second = await revocation_sweep.sweep(second, 2)
    await revocation_sweep.sweep(first, 2)
    assert done == users
    assert await revocation_sweep.sweep(second, 2) == "u1"


def test_only_users_with_something_to_revoke_are_swept(db_session, monkeypatch):
    from sqlalchemy.orm import sessionmaker

    monkeypatch.setattr(revocation_sweep, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    now = utc_now()
    empty = {"instances": {"i": {}}, "grants": {}, "badges": {}, "notifications": [], "background": {}}
    ended = (now - timedelta(minutes=1)).isoformat()
    db_session.add_all([
        ContentBlock(id="workbench_activity:1", payload=empty, updated_by="idle", updated_at=now - timedelta(days=1)),
        ContentBlock(id="workbench_activity:2", payload={**empty, "grants": {"k": {}}}, updated_by="consented",
                     updated_at=now - timedelta(days=1)),
        ContentBlock(id="workbench_approval:1", payload={"userId": "expired", "expiresAt": ended, "revoked": False}),
        ContentBlock(id="workbench_plugin_lease:1",
                     payload={"userId": "leased", "expiresAt": now.timestamp() + 60, "closed": False}),
    ])
    db_session.commit()
    assert revocation_sweep.owners("", 10) == ["consented", "leased"]


def test_rollback_after_ordinary_use(db_session, tmp_path):
    tmp_path.chmod(0o700)
    db_session.add(ContentBlock(id="app_config", payload={"apps": []}))
    db_session.add(ContentBlock(id="workbench_diagnostic:before", payload={"code": "ok"}))
    db_session.commit()
    report = inventory(db_session, tmp_path / "before.json")
    # Somebody opens a page between the inventory and the cutover.
    db_session.add(ContentBlock(id="workbench_diagnostic:between", payload={"code": "ok"}))
    db_session.commit()
    apply(db_session, tmp_path / "before.json", report["digest"], writes_frozen=True)
    for prefix in ("diagnostic", "activity", "approval", "budget", "plugin_lease", "external_ticket"):
        db_session.add(ContentBlock(id=f"workbench_{prefix}:after", payload={"x": 1}))
    db_session.commit()
    done = rollback(db_session, tmp_path / "before.json", report["digest"], tmp_path / "delta.json", writes_frozen=True)
    assert done["status"] == "rolled_back"
    assert db_session.get(ContentBlock, "app_config") is not None
    assert db_session.get(ContentBlock, "workbench_diagnostic:after") is not None


def test_one_directory_that_cannot_be_removed_does_not_stop_the_collection(db_session, monkeypatch):
    from features.desktop.capabilities import store

    for revision in ("stuck", "free"):
        db_session.add(ContentBlock(
            id=plugin_revisions.PLUGIN_REVISION_PREFIX + revision,
            payload={"revision": revision, "slug": "demo", "executionScope": "local"},
        ))
    db_session.commit()

    def remove(kind, profile, slug, revision):
        if revision == "stuck":
            raise PermissionError("in use")

    monkeypatch.setattr(store, "remove_revision", remove)
    plugin_revisions.collect(db_session)
    left = db_session.query(ContentBlock).filter(ContentBlock.id.startswith(plugin_revisions.PLUGIN_REVISION_PREFIX))
    assert [row.payload["revision"] for row in left] == ["stuck"]
    monkeypatch.setattr(store, "remove_revision", lambda *a: False)
    plugin_revisions.collect(db_session)
    assert left.count() == 0
    assert db_session.execute(text("SELECT 1")).scalar() == 1
