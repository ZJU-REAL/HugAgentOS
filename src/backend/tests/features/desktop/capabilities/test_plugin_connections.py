"""Account connection declarations survive export, sync and local installation."""

import io
import json
import zipfile

import pytest
from api.routes.v1.plugins import router
from core.db.engine import Base, get_db
from core.db.models import InstalledPlugin
from features.desktop.capabilities import device_catalog, plugins
from features.desktop.capability import entities
from features.desktop.local.plugins import service as local_plugin_service
from tests.db_support import share_session
from tests.features.desktop.capabilities._cloud_identity import skill_md
from tests.features.desktop.capabilities.test_agents_plugins import cloud_db  # noqa: F401
from tests.http_support import make_api_client


def _bundle_plugin_json(bundle: bytes, slug: str) -> dict:
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        return json.loads(archive.read(f"{slug}/plugin.json"))


@pytest.mark.parametrize("connection", ["yida", "lark", "dingtalk", "email"])
def test_exported_plugin_retains_connection(monkeypatch, connection):
    monkeypatch.setattr(entities, "_user_plugins", lambda uid: [{
        "install_id": "demo@owner", "slug": "demo", "name": "Demo", "connection": connection, "skills": [], "mcp": [],
    }])
    bundle, _ = entities.resolve_plugin_bundle("owner", "demo@owner")
    assert _bundle_plugin_json(bundle, "demo")["connection"] == connection


@pytest.mark.parametrize("connection", ["yida", "lark", "dingtalk", "email"])
def test_device_detail_exposes_connection(index_db, caps_root, monkeypatch, connection):
    monkeypatch.setattr(device_catalog, "_profile", lambda: None)
    monkeypatch.setattr(device_catalog, "_managed_connectors", lambda: [])
    plugins.publish_local_plugin(
        {"slug": "account-demo", "name": "Demo", "connection": connection, "components": {"skills": [], "mcp": []}},
        owner_user_id="owner",
    )
    share_session(monkeypatch, None)
    with make_api_client(router, user="owner", overrides={get_db: lambda: None}) as client:
        response = client.get("/v1/plugins/installed/account-demo/detail")
        assert response.status_code == 200 and response.json()["data"]["connection"] == connection


def test_local_import_preserves_connection(index_db, caps_root, tmp_path, monkeypatch):
    Base.metadata.create_all(index_db.kw["bind"])
    monkeypatch.setattr("features.desktop.local.skills.service._invalidate", lambda: None)
    monkeypatch.setattr(device_catalog, "_profile", lambda: None)
    monkeypatch.setattr(device_catalog, "_managed_connectors", lambda: [])
    root = tmp_path / "package"
    (root / "skills" / "demo").mkdir(parents=True)
    (root / "plugin.json").write_text(json.dumps({
        "name": "account-demo", "version": "1.0.0", "extensions": {"org.hugagent": {"connection": "yida"}},
    }))
    (root / "skills" / "demo" / "SKILL.md").write_text(skill_md("demo", "Demo", description="Demo"))
    installed = local_plugin_service.install("owner", root)
    assert device_catalog.plugin_detail(installed["install_id"], "owner")["connection"] == "yida"


def test_builtin_cloud_bundle_exports_its_manifest_connection(cloud_db):
    with cloud_db() as db:
        db.query(InstalledPlugin).first().slug = "yida"
        db.commit()
    bundle, _ = entities.resolve_plugin_bundle("cloud-u", "sites@cloud-u")
    assert _bundle_plugin_json(bundle, "yida")["connection"] == "yida"
