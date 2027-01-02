"""Cloud site discovery: the agent gets an explicit site_id plus where to edit the source."""

from datetime import datetime, timedelta

import pytest
from features.sites.listing import list_sites
from tests.db_support import file_engine, share_factory


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    from core.foundation.db.models import ChatSession, Project, UserFolder, UserShadow
    from features.sites.models import Site
    from sqlalchemy.orm import sessionmaker

    factory = sessionmaker(bind=file_engine(tmp_path / "cloud.db"))
    share_factory(monkeypatch, factory)
    base = datetime(2026, 9, 1, 12, 0, 0)

    def site(key, slug, project, version, age, **extra):
        return Site(
            site_id=f"site-{key}",
            slug=slug,
            user_id="owner",
            project_id=project,
            title=slug,
            entry_file="index.html",
            current_version=version,
            updated_at=base - timedelta(days=age),
            **extra,
        )

    with factory() as db:
        db.add(UserShadow(user_id="owner", username="owner"))
        for key, name in (("a", "产品介绍站"), ("b", "data-board")):
            db.add(UserFolder(folder_id=f"folder-{key}", user_id="owner", name=name))
            db.add(
                Project(
                    project_id=f"proj-{key}",
                    name=name,
                    kind="personal",
                    owner_user_id="owner",
                    linked_folder_id=f"folder-{key}",
                )
            )
        db.add(ChatSession(chat_id="chat-in-a", user_id="owner", project_id="proj-a"))
        db.add(ChatSession(chat_id="chat-loose", user_id="owner"))
        build = {"build": {"kind": "build", "source_dir": "/workspace/board"}}
        db.add(site("static", "intro", "proj-a", 3, 2))
        db.add(site("build", "board", "proj-b", 1, 0, extra_data=build))
        db.add(site("legacy", "old", None, 1, 5))
        db.commit()


def test_every_site_reports_where_its_source_can_be_edited(cloud):
    entries = {e["site_id"]: e for e in list_sites("owner", "chat-loose")}
    assert set(entries) == {"site-static", "site-build", "site-legacy"}
    assert all(e["in_current_project"] is False for e in entries.values())
    static, build, legacy = (entries["site-" + key] for key in ("static", "build", "legacy"))
    # The logical /myspace path is what the agent can type.
    assert static["source_dir"] == static["publish_dir"] == "/myspace/产品介绍站"
    assert (static["kind"], static["url"], static["version"]) == ("static", "/site/intro/", 3)
    assert static["editable"] is True
    # A built site has no publish_dir, so the agent rebuilds instead of publishing sources.
    assert (build["kind"], build["source_dir"]) == ("build", "/myspace/data-board")
    assert build["publish_dir"] == ""
    assert legacy["editable"] is False and legacy["source_dir"] == ""


def test_current_project_site_sorts_first(cloud):
    entries = list_sites("owner", "chat-in-a")
    assert entries[0]["site_id"] == "site-static"
    assert [e["in_current_project"] for e in entries] == [True, False, False]


def test_listing_is_scoped_to_the_asking_account(cloud):
    assert list_sites("someone-else", "chat-loose") == []
    assert list_sites("", "chat-loose") == []


def test_internal_endpoint_serves_the_mcp_tool(cloud, monkeypatch):
    from features.sites.api import internal_sites
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.delenv("BACKEND_INTERNAL_TOKEN", raising=False)
    app = FastAPI()
    app.include_router(internal_sites.router)
    client = TestClient(app)

    payload = client.post(
        "/v1/internal/sites/list", json={"user_id": "owner", "chat_id": "chat-in-a"}
    ).json()["data"]
    assert payload["ok"] is True
    assert payload["count"] == 3
    assert payload["items"][0]["site_id"] == "site-static"

    anonymous = client.post("/v1/internal/sites/list", json={}).json()["data"]
    assert "error" in anonymous


def test_limit_is_clamped_to_a_context_safe_window(cloud):
    assert len(list_sites("owner", "chat-loose", limit=1)) == 1
    assert len(list_sites("owner", "chat-loose", limit=999)) == 3
