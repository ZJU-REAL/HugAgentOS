"""Actual upload/edit/disable/delete routes must publish the desktop installation."""

import pytest
from api.routes.v1 import admin_skills, catalog, me_capabilities
from core.capabilities.skills.loading.loader_factory import get_skill_loader
from core.foundation.db.engine import get_db
from core.foundation.db.models import AdminSkill
from features.desktop.api import desktop_capabilities
from features.desktop.capabilities import registry, skill_candidates, skills, store
from tests.db_support import share_factory
from tests.features.desktop.capabilities._cloud_identity import skill_md, zip_files
from tests.http_support import make_api_client


@pytest.fixture
def local_client(index_db, caps_root, tmp_path, monkeypatch):
    with index_db() as db:
        AdminSkill.__table__.create(db.get_bind(), checkfirst=True)
    share_factory(monkeypatch, index_db)
    monkeypatch.setenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", "test-config-only")
    monkeypatch.setenv("SANDBOX_SKILLS_DIR", str(tmp_path / "workspace" / "skills"))
    monkeypatch.setattr(skill_candidates, "builtin_candidates", lambda: [])
    monkeypatch.setattr("features.desktop.bridge.identity.get_state", lambda: None)
    monkeypatch.setattr(me_capabilities, "_require_flag", lambda *args: None)
    monkeypatch.setattr("core.capabilities.skills.management.ensure_ontology_build_valid", lambda *a, **kw: None)
    monkeypatch.setattr("core.capabilities.skills.cache_refresh.load_catalog", lambda **kwargs: {})

    def database():
        with index_db() as db:
            yield db

    yield make_api_client(
        me_capabilities.router, desktop_capabilities.router, admin_skills.router, catalog.router,
        user="owner",
        overrides={get_db: database, admin_skills.require_config: lambda: None},
    )
    get_skill_loader(reset=True)


def test_upload_edit_disable_delete_reaches_real_installation_list(local_client):
    payload = zip_files({
        "SKILL.md": skill_md("uploaded-local", "Initial content", description="uploaded fixture"),
        "scripts/value.txt": "v1",
    })
    response = local_client.post("/v1/me/skills/upload", files={"file": ("skill.zip", payload, "application/zip")})
    assert response.status_code == 201, response.text
    iid, sid = response.json()["data"]["install_id"], response.json()["data"]["skill_id"]
    first = registry.get(iid)
    assert first is not None and first.ready and first.payload["from_db"] is False
    listing = local_client.get("/v1/desktop/capabilities/installations?kind=skill")
    assert listing.status_code == 200 and iid in {item["install_id"] for item in listing.json()["data"]["items"]}
    old = store.get("skill", "local", sid, first.resolved_revision)
    assert local_client.put(f"/v1/me/skills/{sid}/files/scripts/value.txt", json={"content": "v2"}).status_code == 200
    updated = registry.get(iid)
    assert updated.resolved_revision != first.resolved_revision
    assert (old.path / "scripts/value.txt").read_text() == "v1"
    assert (store.get("skill", "local", sid, updated.resolved_revision).path / "scripts/value.txt").read_text() == "v2"
    assert local_client.patch(f"/v1/catalog/skill/{sid}", json={"enabled": False}).status_code == 200
    assert not registry.get(iid).enabled and sid not in skills.resolve_for_user("owner").chosen
    assert local_client.delete(f"/v1/me/skills/{sid}").status_code == 200
    assert registry.get(iid).state == "removed" and sid not in skills.resolve_for_user("owner").chosen and old.path.is_dir()
