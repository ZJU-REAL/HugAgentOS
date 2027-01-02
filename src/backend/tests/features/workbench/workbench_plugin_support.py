"""UI-only sample package and shared helpers for workbench HTTP tests."""

from datetime import datetime, timedelta
import io
import json
import time
import zipfile
from contextlib import contextmanager
from dataclasses import replace

from sqlalchemy.orm import sessionmaker

from core.foundation.auth.backend import get_current_user
from core.foundation.config.settings import settings
from core.foundation.db import engine as db_engine
from core.foundation.db.engine import get_db
from core.foundation.db.models.plugin_resource import PluginResource
from tests.db_support import file_engine, share_factory
from tests.http_support import make_user, session_boundary


def package(
    entry="web/index.html",
    required=None,
    html="<h1>Package page</h1>",
    assets=None,
    *,
    mutate_manifest=None,
):
    app = {
        "schemaVersion": "1.0.0",
        "id": "reports",
        "title": "SDK reports",
        "target": {"kind": "plugin", "moduleId": "page"},
    }
    if required:
        app["compatibility"] = {"requiredCapabilities": required}
    manifest = {
        "name": "wb-sdk-reports",
        "version": "1.0.0",
        "extensions": {
            "org.hugagent": {
                "ui": {
                    "version": 3,
                    "contributes": {
                        "modules": [
                            {
                                "id": "page",
                                "surface": "workspace",
                                "entry": entry,
                                "title": "Reports",
                                "grants": [],
                            }
                        ],
                        "applications": [app],
                    },
                }
            }
        },
    }
    if mutate_manifest is not None:
        mutate_manifest(manifest)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as z:
        z.writestr("plugin.json", json.dumps(manifest))
        z.writestr("web/index.html", html)
        for path, data in (assets or {}).items():
            z.writestr(path, data)
    return output.getvalue()


def ui_of(manifest):
    """The contributions block a ``mutate_manifest`` callback edits."""
    return manifest["extensions"]["org.hugagent"]["ui"]["contributes"]


def import_package(client, payload):
    response = client.post(
        "/v1/plugins/import", files={"file": ("plugin.zip", payload, "application/zip")}
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def plugin_items(client):
    items = client.get("/v1/workbench/catalog").json()["data"]["items"]
    return [i for i in items if i["declaration"]["target"]["kind"] == "plugin"]


def act_as(client, user_id, username="Other"):
    user = make_user(user_id, username)
    client.app.dependency_overrides[get_current_user] = lambda: user


def use_own_sessions(client, db_session, monkeypatch):
    """Every request opens its own session on the test database, as concurrent workers do."""
    factory = sessionmaker(bind=db_session.get_bind())

    def database():
        with factory() as db:
            yield db

    client.app.dependency_overrides[get_db] = database
    share_factory(monkeypatch, factory)


@contextmanager
def session_app(monkeypatch, tmp_path, users, **options):
    """The real app behind session login, whatever AUTH_MODE is, on a database of its own."""
    logins = replace(settings.session, store_type="memory")
    monkeypatch.setitem(vars(settings), "auth", replace(settings.auth, mode="session"))
    monkeypatch.setitem(vars(settings), "session", logins)
    shared = db_engine.engine
    own = file_engine(tmp_path / "session-app.db")
    monkeypatch.setattr(db_engine, "engine", own)
    # Modules hold SessionLocal by name: rebind the factory itself, not the attribute.
    db_engine.SessionLocal.configure(bind=own)
    try:
        with session_boundary(users, **options) as boundary:
            yield boundary
    finally:
        db_engine.SessionLocal.configure(bind=shared)
        own.dispose()


def plugin_resource(resource_id, user_id, item, instance_id, **fields):
    """An active resource row bound to a catalog item; no worker is started."""
    binding = item["binding"]
    values = dict(
        resource_id=resource_id,
        user_id=user_id,
        chat_id=None,
        application_key=item["applicationKey"],
        instance_id=instance_id,
        install_id=binding["installId"],
        revision=binding["packageRevision"],
        slug=binding["slug"],
        module_id="page",
        scope=binding["executionScope"],
        descriptor="{}",
        status="active",
        request_digest=resource_id,
        created_at=time.time(),
        expires_at=time.time() + 60,
    )
    return PluginResource(**{**values, **fields})


def freeze_datetime(monkeypatch, module, initial: datetime):
    """Replace ``module.datetime`` with a controllable subclass whose ``now()`` returns ``Clock.instant``."""

    class Clock(datetime):
        instant = initial

        @classmethod
        def now(cls, tz=None):
            return cls.instant if tz else cls.instant.replace(tzinfo=None)

        @classmethod
        def advance(cls, seconds: float = 0, **delta_kw) -> datetime:
            cls.instant = cls.instant + timedelta(seconds=seconds, **delta_kw)
            return cls.instant

    monkeypatch.setattr(module, "datetime", Clock)
    return Clock
