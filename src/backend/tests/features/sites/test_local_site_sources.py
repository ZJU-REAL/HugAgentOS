"""Desktop source preparation and editing are local, durable and account scoped."""

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core.foundation.db.models import ChatSession, Project
from features.sites import local_sources as sources
from features.sites.desktop_publish import localize_site_result, package_local_site
from features.sites.listing import list_sites
from features.sites.packaging import safe_extract_tar
from tests.features.sites.test_local_project_site_publish import (
    OWNER, local_project, pack_index_only, refuse_to_pack, unbind_chat,
)

CLOUD = "https://cloud.example"


def sign_in(monkeypatch, subject="cloud-user", base=CLOUD):
    monkeypatch.setattr(sources, "current_cloud", lambda: (base, subject))


def tool_result(**published):
    return {"content": [{"type": "text", "text": json.dumps({"ok": True, **published})}]}


def save_receipt(source, chat="chat", project="project", **published):
    context = {"project_id": project, "source_dir": str(source), "publish_dir": str(source)}
    sources.save_receipt("owner", chat, context, {"site_id": "site", **published}, CLOUD)


def test_prepare_site_creates_real_local_project_before_generation(local_project, monkeypatch):
    root, factory = local_project
    from features.sites.api import local_site_sources as route
    from core.foundation.auth.backend import get_current_user
    from types import SimpleNamespace

    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", str(root.parent / "managed"))
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="owner")
    response = TestClient(app).post("/v1/local/site-sources/prepare", json={"title": "My site"})
    assert response.status_code == 200, response.text
    prepared = response.json()["data"]
    assert Path(prepared["source_dir"]).is_dir()
    from core.workspace.projects.edition import ProjectService

    with factory() as db:
        project = ProjectService(db).get(prepared["project_id"], "owner")
        assert project["kind"] == "local"


def test_editor_reuses_replacement_when_original_chat_was_deleted(local_project, monkeypatch):
    root, factory = local_project
    from datetime import datetime

    sign_in(monkeypatch)
    save_receipt(root)
    with factory() as db:
        db.get(ChatSession, "chat").deleted_at = datetime.utcnow()
        db.commit()
    first = sources.open_editor("owner", "site")
    second = sources.open_editor("owner", "site")
    assert first["chat_id"] != "chat"
    assert second["chat_id"] == first["chat_id"]


@pytest.mark.parametrize("url", ["/site/report/", "https://cloud.example/site/report/"])
def test_known_cloud_success_survives_local_receipt_failure(local_project, monkeypatch, url):
    root, _ = local_project

    def fail(*args, **kwargs):
        raise HTTPException(403, "project removed during upload")

    monkeypatch.setattr('features.sites.local_sources.save_receipt', fail)
    result = tool_result(site_id="cloud-site", url=url)
    source = {"project_id": "project", "source_dir": str(root), "publish_dir": str(root)}
    localize_site_result(result, CLOUD, {"_desktop_source": source}, OWNER)
    published = json.loads(result["content"][0]["text"])
    assert published["ok"] is True
    assert published["site_id"] == "cloud-site"
    assert published["url"] == "https://cloud.example/site/report/"
    assert published["local_source_warning"]


def test_reassociation_moves_site_binding_to_one_project(local_project, monkeypatch):
    root, factory = local_project
    sign_in(monkeypatch)
    save_receipt(root)
    other = root.parent / "other-project"
    other.mkdir()
    (other / "index.html").write_text("second source")
    with factory() as db:
        db.add(Project(
            project_id="other", name="Other", kind="local", owner_user_id="owner",
            extra_data={"local": {"path": str(other)}},
        ))
        db.add(ChatSession(chat_id="other-chat", user_id="owner", project_id="other"))
        db.commit()
    save_receipt(other, chat="other-chat", project="other")
    assert len(sources.list_sources("owner")) == 1
    assert sources.open_editor("owner", "site")["project_id"] == "other"


def test_source_must_already_be_inside_local_project(local_project):
    root, _ = local_project
    outside = root.parent / "scratch-site"
    outside.mkdir()
    (outside / "index.html").write_text("scratch")
    with pytest.raises(ValueError, match="必须位于"):
        sources.validate_source("owner", "chat", str(outside), str(root))
    with pytest.raises(ValueError, match="必须位于"):
        sources.validate_source("owner", "chat", str(root), str(outside))
    assert sources.validate_source("owner", "chat", str(root), str(root))["project_id"] == "project"


def test_local_publish_requires_current_chat(local_project, monkeypatch):
    refuse_to_pack(monkeypatch)
    with pytest.raises(ValueError, match="当前会话标识"):
        asyncio.run(package_local_site({}, {"x-current-user-id": "owner"}))


def test_project_query_from_new_chat_and_explicit_publish(local_project, monkeypatch):
    root, factory = local_project
    sign_in(monkeypatch)
    page = root / "sites" / "resume"
    page.mkdir(parents=True)
    (page / "index.html").write_text("<h1>original</h1>")
    save_receipt(page, site_id="original-site", title="Resume", url="/site/resume/", version=1)
    with factory() as db:
        db.add(ChatSession(chat_id="new-chat", user_id="owner", project_id="project"))
        db.commit()

    entry = list_sites("owner", "new-chat")[0]
    assert entry["site_id"] == "original-site"
    assert entry["publish_dir"] == str(page)
    assert entry["url"] == "https://cloud.example/site/resume/"
    assert entry["in_current_project"] is True
    (page / "index.html").write_text("<h1>Zhang San resume</h1>")

    pack_index_only(monkeypatch)
    headers = {**OWNER, "x-chat-id": "new-chat"}
    data, options = asyncio.run(package_local_site(
        {"title": "Resume", "src_dir": entry["publish_dir"], "site_id": entry["site_id"]}, headers,
    ))
    assert json.loads(options)["site_id"] == "original-site"
    assert safe_extract_tar(data) == [("index.html", b"<h1>Zhang San resume</h1>")]
    assert (root / "index.html").read_text() == "<h1>desktop build</h1>"
    with pytest.raises(ValueError, match="src_dir"):
        asyncio.run(package_local_site({"title": "Resume"}, headers))
    # Explicit creation remains creation even in the original publishing chat.
    _, options = asyncio.run(
        package_local_site({"title": "New site", "src_dir": str(page)}, OWNER)
    )
    assert json.loads(options)["site_id"] == ""


def test_project_query_reports_account_switch_as_error(local_project, monkeypatch):
    states = iter([(CLOUD, "a"), (CLOUD, "a"), (CLOUD, "b"), (CLOUD, "b")])
    monkeypatch.setattr(sources, "current_cloud", lambda: next(states))

    with pytest.raises(HTTPException) as excinfo:
        list_sites("owner", "chat")
    assert excinfo.value.status_code == 409


def test_unbound_site_can_publish_open_edit_and_republish(local_project, monkeypatch, tmp_path):
    from core.workspace.sandbox.path_rules.paths import session_root

    _, factory = local_project
    workspace = str(tmp_path / "workspace 中文")
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", workspace)
    sign_in(monkeypatch)
    unbind_chat(factory)
    page = Path(session_root(workspace, "chat")) / "sites" / "demo"
    page.mkdir(parents=True)
    (page / "index.html").write_text("first")

    pack_index_only(monkeypatch)
    args = {"src_dir": "sites/demo", "title": "Unbound"}
    asyncio.run(package_local_site(args, OWNER))
    result = tool_result(site_id="unbound-site", url="/site/demo/", version=1)
    localize_site_result(result, CLOUD, args, OWNER)
    payload = json.loads(result["content"][0]["text"])
    assert "local_source_warning" not in payload
    entry = sources.open_editor("owner", "unbound-site")
    assert entry["chat_id"] == "chat" and entry["project_id"] == ""
    assert sources.open_editor("owner", "unbound-site")["chat_id"] == "chat"
    assert entry["source_dir"] == str(page)
    assert list_sites("owner", "chat")[0]["editable"] is True
    (page / "index.html").write_text("edited")
    update_args = {"site_id": entry["site_id"], "src_dir": entry["publish_dir"]}
    data, options = asyncio.run(package_local_site(update_args, OWNER))
    assert safe_extract_tar(data) == [("index.html", b"edited")]
    assert json.loads(options)["site_id"] == "unbound-site"
    result = tool_result(site_id="unbound-site", url="/site/demo/", version=2)
    localize_site_result(result, CLOUD, update_args, OWNER)
    assert "local_source_warning" not in json.loads(result["content"][0]["text"])
    assert len(sources.list_sources("owner")) == 1
    with factory() as db:
        assert db.get(ChatSession, "chat").project_id is None
        assert db.query(Project).count() == 1  # no implicit project creation
    assert sources.list_sources("stranger") == []
    for account in ({"subject": "other-account"}, {"base": "https://other.example"}):
        sign_in(monkeypatch, **account)
        assert sources.list_sources("owner") == []
    sign_in(monkeypatch)
    with factory() as db:
        chat = db.get(ChatSession, "chat")
        metadata = dict(chat.extra_data)
        # A forged receipt cannot expose another conversation's files.
        metadata["desktop_sites"] = [{**metadata["desktop_sites"][0], "source_dir": str(tmp_path)}]
        chat.extra_data = metadata
        db.commit()
    assert sources.list_sources("owner") == []
    with pytest.raises(HTTPException) as error:
        sources.open_editor("owner", "unbound-site")
    assert error.value.status_code == 404
