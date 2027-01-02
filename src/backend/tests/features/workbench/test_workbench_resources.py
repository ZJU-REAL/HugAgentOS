"""Public resource lifecycle seam with isolated SQLite and a fake runtime boundary."""

import importlib.util
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from core.foundation.db.models.plugin_resource import PluginResource
from features.hosted_apps.resources import admission as application
from core.capabilities.plugin_resources import installation, owners
from core.capabilities.plugin_resources.workers import service
from core.capabilities.plugin_resources import store
from core.capabilities.plugin_resources.crypto import encrypt_secret
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from tests.db_support import memory_engine, share_bind
from tests.http_support import make_api_client


@pytest.fixture(autouse=True)
def encryption_key(monkeypatch):
    monkeypatch.setenv("PLUGIN_RESOURCE_SECRET_KEY", "isolated-wb11-test-key")


@pytest.fixture
def resource_db(monkeypatch):
    engine = memory_engine()
    # Closing a worker opens sessions of its own (core.foundation.db.threads.run_in_session).
    share_bind(monkeypatch, engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def record(**changes):
    values = dict(
        resource_id="r",
        user_id="owner",
        chat_id=None,
        application_key="plugin:key",
        instance_id="instance",
        install_id="install",
        revision="revision",
        slug="fixture",
        module_id="page",
        scope="cloud",
        descriptor=encrypt_secret("{}"),
        status="active",
        request_digest="digest",
        created_at=time.time(),
        expires_at=time.time() + 60,
    )
    return PluginResource(**{**values, **changes})


def authorize(monkeypatch):
    # Import the exact resolver before patching legacy resolution to avoid cached fake imports.
    from features.workbench import catalog, installation_binding

    monkeypatch.setattr(
        catalog,
        "readable",
        lambda db, user, key: {
            "availability": {"available": True},
            "binding": {"installId": "install", "packageRevision": "revision", "slug": "fixture"},
            "declaration": {"target": {"kind": "plugin", "moduleId": "page"}},
        },
    )
    monkeypatch.setattr(
        installation,
        "resolve",
        lambda *args: SimpleNamespace(revision="revision", install_id="install", slug="fixture"),
    )
    monkeypatch.setattr(installation_binding, "resolve", lambda *args: installation.resolve(*args))
    monkeypatch.setattr(owners, "execution_scope", lambda: "cloud")


@pytest.mark.parametrize(
    "changes",
    [
        {"chat_id": "chat"},
        {"application_key": None},
        {"instance_id": None},
        {"instance_id": ""},
        {"application_key": ""},
    ],
)
def test_database_rejects_ambiguous_or_absent_owner(resource_db, changes):
    resource_db.add(record(**changes))
    with pytest.raises(IntegrityError):
        resource_db.commit()


def test_cross_user_instance_install_revision_and_scope_rejected(resource_db, monkeypatch):
    authorize(monkeypatch)
    row = record()
    resource_db.add(row)
    resource_db.commit()
    assert application.owned(resource_db, "owner", "plugin:key", "instance", "r") == row
    for user, key, instance in [
        ("other", "plugin:key", "instance"),
        ("owner", "plugin:other", "instance"),
        ("owner", "plugin:key", "other"),
    ]:
        with pytest.raises(HTTPException):
            application.owned(resource_db, user, key, instance, "r")
    for name, value in [("install_id", "other"), ("revision", "old"), ("scope", "local")]:
        old = getattr(row, name)
        setattr(row, name, value)
        with pytest.raises(HTTPException):
            service.authorized(resource_db, "r", "owner")
        setattr(row, name, old)


async def test_close_is_idempotent_revokes_tickets_and_prevents_lease(resource_db, monkeypatch):
    authorize(monkeypatch)
    row = record()
    resource_db.add(row)
    resource_db.commit()
    ticket = store.ticket(resource_db, row, "https://host.test")
    await service.close(row)
    await service.close(row)
    resource_db.refresh(row)
    assert row.status == "closed"
    assert store.consume(resource_db, ticket, "r", "https://host.test") is None
    with pytest.raises(HTTPException) as error:
        await application.renew("owner", "plugin:key", "instance", "r")
    assert error.value.status_code == 410


async def test_janitor_cleans_expired_application_and_continues_after_failure(
    resource_db, monkeypatch
):

    first, second = record(resource_id="a", expires_at=0), record(resource_id="b", expires_at=0)
    resource_db.add_all([first, second])
    resource_db.commit()
    close = service.close

    async def sometimes(row):
        if row.resource_id == "a":
            raise RuntimeError("injected cleanup failure")
        await close(row)

    monkeypatch.setattr(service, "close", sometimes)
    await service.reconcile()
    resource_db.expire_all()
    assert second.status == "closed"
    assert first.status == "active"


def legacy_resources():
    """A plugin_resources table from before application owners, holding one chat resource."""
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE plugin_resources "
            "(resource_id VARCHAR(64) PRIMARY KEY, chat_id VARCHAR(128) NOT NULL)"
        )
        connection.exec_driver_sql("INSERT INTO plugin_resources VALUES ('old','chat')")
    return engine


ADD_APPLICATION_ROW = (
    "INSERT INTO plugin_resources (resource_id,application_key,instance_id) "
    "VALUES ('app','plugin:key','instance')"
)
OLD_CHAT = "SELECT chat_id FROM plugin_resources WHERE resource_id='old'"


def test_desktop_owner_upgrade_preserves_chat_and_is_reentrant():
    from core.foundation.db.upgrades.resource_owner_upgrade import reconcile_resource_owners

    engine = legacy_resources()
    reconcile_resource_owners(engine)
    reconcile_resource_owners(engine)
    with engine.begin() as connection:
        assert connection.exec_driver_sql(OLD_CHAT).scalar() == "chat"
        connection.exec_driver_sql(ADD_APPLICATION_ROW)
        assert inspect(connection).get_columns("plugin_resources")[1]["nullable"]


def test_server_migration_is_reentrant_and_refuses_lossy_downgrade():
    path = Path(__file__).parents[3] / "alembic/versions/workbenchresources01_application_owner.py"
    spec = importlib.util.spec_from_file_location("wb11_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with legacy_resources().begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
            connection.exec_driver_sql(ADD_APPLICATION_ROW)
            with pytest.raises(RuntimeError, match="Export application resource"):
                migration.downgrade()
            connection.exec_driver_sql("DELETE FROM plugin_resources WHERE resource_id='app'")
            migration.downgrade()
        columns = {c["name"] for c in inspect(connection).get_columns("plugin_resources")}
        assert columns == {"resource_id", "chat_id"}
        assert connection.exec_driver_sql(OLD_CHAT).scalar() == "chat"


async def test_open_retries_share_worker_and_closed_request_never_replays(resource_db, monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from core.workspace.sandbox import factory
    import core.workspace.sandbox.processes.interactive as interactive

    authorize(monkeypatch)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"closed":false}')

        do_POST = do_GET

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    module = {
        "id": "page",
        "resource": {"entry": "runtime", "callable": "worker:run"},
        "grants": ["resource.attach", "resource.command"],
    }
    selected = SimpleNamespace(
        revision="revision",
        install_id="install",
        slug="fixture",
        ui={"contributes": {"modules": [module]}},
    )
    monkeypatch.setattr(installation, "resolve", lambda *args: selected)
    worker = {
        "url": f"http://127.0.0.1:{server.server_port}",
        "headers": {"X-Test": "isolated"},
        "process_id": "worker",
        "provider": "test",
    }
    launch = AsyncMock(return_value=worker)
    monkeypatch.setattr(interactive, "launch", launch)
    monkeypatch.setattr(factory, "get_sandbox_provider", lambda: SimpleNamespace(name="test"))
    binding = ("install", "revision", "cloud", "page")
    args = ("owner", "plugin:key", "instance", *binding, "request")
    try:
        first = await application.create(*args)
        second = await application.create(*args)
        assert first["resource_id"] == second["resource_id"]
        assert first["chat_id"] is None
        assert launch.await_count == 1
        assert launch.await_args.args[4].startswith("workbench-")
        row = application.owned(
            resource_db, "owner", "plugin:key", "instance", first["resource_id"]
        )
        await service.close(row)
        with pytest.raises(HTTPException) as error:
            await application.create(*args)
        assert error.value.status_code == 410
        assert launch.await_count == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def test_revocation_blocks_reads_but_owner_can_still_release(resource_db, monkeypatch):
    authorize(monkeypatch)
    row = record()
    resource_db.add(row)
    resource_db.commit()
    from features.workbench import catalog

    def revoked(*args):
        raise HTTPException(404, "app_not_found")

    monkeypatch.setattr(catalog, "readable", revoked)
    with pytest.raises(HTTPException):
        service.authorized(resource_db, "r", "owner")
    closing = application.owned(
        resource_db, "owner", "plugin:key", "instance", "r", allow_closed=True
    )
    await service.close(closing)
    resource_db.refresh(closing)
    assert closing.status == "closed"


def test_authenticated_http_lease_close_and_instance_isolation(resource_db, monkeypatch):
    from features.workbench.api.workbench import router

    authorize(monkeypatch)
    resource_db.add(record())
    resource_db.commit()
    module = {"id": "page", "grants": ["resource.command"]}
    monkeypatch.setattr(
        owners,
        "resolve_installation",
        lambda *args: SimpleNamespace(ui={"contributes": {"modules": [module]}}),
    )
    dispatched = AsyncMock(return_value={"accepted": True})
    monkeypatch.setattr(service, "command", dispatched)
    client = make_api_client(router, db_session=resource_db, user="owner")
    prefix = "/v1/workbench/applications/plugin:key/instances/{}/resources/r"
    own, foreign = prefix.format("instance"), prefix.format("other")
    command = {"id": "cmd", "action": "refresh", "params": {}}
    assert client.post(own + "/lease", json={}).status_code == 200
    assert client.post(own + "/command", json=command).status_code == 200
    assert client.post(foreign + "/command", json=command).status_code == 404
    assert client.post(foreign + "/lease", json={}).status_code == 404
    dispatched.assert_awaited_once()
    assert client.post(own + "/lease", content="").status_code == 415
    for _ in range(2):
        closed = client.delete(own, headers={"Content-Type": "application/json"})
        assert closed.status_code == 200
    assert client.post(own + "/lease", json={}).status_code == 410
