"""PostgreSQL row contention must not freeze site HTTP or health requests.

Opt in with TEST_POSTGRES_URL pointing to a disposable/local PostgreSQL database.
Every test run creates and removes its own schema; no existing tables are touched.
"""

import os
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import pytest
from api.health import router as health_router
from features.sites.api import sites_serve
from features.sites.api import internal_sites, sites
from core.foundation.db.engine import Base, get_db
from features.sites.models import Site
from core.foundation.db.models import UserShadow
from features.sites.service import SiteService
from core.workspace.files.storage.local import LocalStorageBackend
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory
from tests.http_support import make_api_app

pytestmark = pytest.mark.postgres


@pytest.fixture
def site_http(tmp_path, monkeypatch):
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is required for PostgreSQL site contention tests")

    schema = "test_site_contention_" + uuid4().hex[:12]
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    # Bound the broken version's wait so a regression fails instead of hanging pytest.
    engine = create_engine(
        url,
        connect_args={
            "application_name": schema,
            "options": f"-c search_path={schema} -c lock_timeout=2000 -c statement_timeout=5000",
        },
    )
    factory = sessionmaker(bind=engine)
    try:
        Base.metadata.create_all(engine)
        monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
        storage = LocalStorageBackend()
        monkeypatch.setattr('core.workspace.files.storage.get_storage', lambda: storage)
        monkeypatch.setattr('features.sites.service.get_storage', lambda: storage)
        share_factory(monkeypatch, factory)
        monkeypatch.setattr('features.desktop.auth.bridge.bridge_enabled', lambda: False)
        monkeypatch.setenv("BACKEND_INTERNAL_TOKEN", "site-test-only")

        async def pack_directory(*args, **kwargs):
            return [("index.html", b"<h1>updated</h1>")], None

        monkeypatch.setattr(internal_sites, "pack_and_fetch_dir", pack_directory)
        with factory() as db:
            db.add(UserShadow(user_id="site-owner", username="site-owner"))
            db.commit()
            service = SiteService(db)
            site = service.publish(
                user_id="site-owner",
                title="Contention fixture",
                slug="contention-fixture",
                files=[("index.html", b"<h1>site</h1>")],
            )
            site_id = site.site_id

        def database():
            with factory() as db:
                yield db

        app = make_api_app(health_router, sites.router, sites_serve.router, internal_sites.router, user=lambda: SimpleNamespace(user_id='site-owner'), overrides={get_db: database})
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, factory, engine, schema, site_id
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.mark.parametrize("operation", ["page", "publish"])
def test_site_lock_wait_does_not_block_health(site_http, operation):
    client, factory, engine, schema, site_id = site_http
    root = "/site/contention-fixture"
    requests = {
        "page": ("GET", root + "/", {}),
        "publish": (
            "POST",
            "/v1/internal/sites/publish",
            {
                "headers": {"X-Internal-Token": "site-test-only"},
                "json": {"user_id": "site-owner", "title": "Updated", "site_id": site_id},
            },
        ),
    }
    with factory() as holder:
        holder.query(Site).filter_by(site_id=site_id).with_for_update().one()
        with ThreadPoolExecutor(max_workers=1) as pool:
            method, path, kwargs = requests[operation]
            pending = pool.submit(client.request, method, path, **kwargs)
            try:
                # Verify that we actually exercised a PostgreSQL lock wait before probing.
                deadline = monotonic() + 4
                waiting = False
                while monotonic() < deadline and not pending.done():
                    with engine.connect() as db:
                        waiting = db.execute(
                            text(
                                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                                "WHERE application_name=:name AND wait_event_type='Lock')"
                            ),
                            {"name": schema},
                        ).scalar()
                    if waiting:
                        break
                    sleep(0.01)
                assert waiting, "request did not reach the intended row-lock contention"
                started = monotonic()
                health = client.get("/health")
                elapsed = monotonic() - started
            finally:
                holder.rollback()
            response = pending.result(timeout=6)
        assert health.status_code == 200
        assert elapsed < 0.75, f"{operation} blocked unrelated health requests for {elapsed:.2f}s"
        assert response.status_code == 200, response.text
        if operation == "publish":
            assert response.json()["data"].get("ok"), response.text


def test_view_count_timeout_does_not_break_the_page(site_http):
    client, factory, _, _, site_id = site_http
    with factory() as holder:
        holder.query(Site).filter_by(site_id=site_id).with_for_update().one()
        try:
            # Let the counting UPDATE really reach lock_timeout, not an early unlock.
            response = client.get("/site/contention-fixture/")
            assert response.status_code == 200
            assert response.content == b"<h1>site</h1>"
            assert "sandbox" in response.headers["content-security-policy"]
        finally:
            holder.rollback()
    assert client.get("/site/contention-fixture/").status_code == 200
    assert client.get("/health").status_code == 200


def test_a_page_is_sent_before_its_view_is_counted(site_http, monkeypatch):
    """The visitor must not wait for the site's row while somebody publishes."""
    import asyncio

    client, factory, _, _, site_id = site_http
    sent = {}

    async def visit():
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.body":
                sent.setdefault("at", monotonic())

        path = "/site/contention-fixture/"
        await client.app({
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "path": path,
            "raw_path": path.encode(), "query_string": b"", "headers": [(b"host", b"testserver")],
            "client": ("127.0.0.1", 1), "server": ("testserver", 80), "scheme": "http", "root_path": "",
        }, receive, send)

    with factory() as holder:
        holder.query(Site).filter_by(site_id=site_id).with_for_update().one()
        started = monotonic()
        asyncio.run(visit())
        finished = monotonic() - started
        holder.rollback()
    assert sent["at"] - started < 0.5
    assert finished < 1.8, "counting waits about a second at most, not the pool's whole lock timeout"
