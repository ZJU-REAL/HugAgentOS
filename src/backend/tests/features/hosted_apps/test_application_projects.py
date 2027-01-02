"""MCP source projects through the owner API, with disposable independent stores."""

import json

import pytest
from core.foundation.auth.backend import get_current_user
from tests.features.hosted_apps.test_application_hosting import create, create_mcp, data, hosted, mcp_tool, table


@pytest.fixture
def projects(hosted, monkeypatch):
    from api.routes.v1.chats.sessions import router as chats_router
    from api.routes.v1.projects import router
    from features.hosted_apps.api.application_transports import internal_router

    client, _ = hosted
    client.app.include_router(router)
    client.app.include_router(chats_router, prefix="/v1/chats")
    client.app.include_router(internal_router)
    monkeypatch.setattr('features.sites.api.internal_site_auth._check_internal_token', lambda _: None)
    return client


def save_source(client, editor, definition):
    content = definition if isinstance(definition, str) else json.dumps(definition)
    data(client.put(
        f"/v1/projects/{editor['project_id']}/source",
        json={"path": "mcp.json", "content": content, "revision": editor["revision"]},
    ))


def test_project_definition_publishes_same_service_and_rejects_stale_source(projects):
    client = projects
    app = create_mcp(client)
    table(client, app["id"])
    editor = data(client.post(f"/v1/applications/{app['id']}/editor"))
    assert editor["project_id"] == app["project_id"] and "token" not in str(editor)
    definition = {
        **editor["definition"],
        "tools": [mcp_tool("find_entries")],
    }
    save_source(client, editor, definition)
    first = data(client.post(f"/v1/applications/{app['id']}/mcp/project"))
    assert first["version"] == 1 and first["project_synced"]
    latest = data(client.post(f"/v1/applications/{app['id']}/editor"))
    assert latest["definition"]["version"] == 1
    definition["tools"][0]["description"] = "Updated description"
    save_source(client, latest, definition)
    assert client.post(f"/v1/applications/{app['id']}/mcp/project").status_code == 409
    definition["version"] = 1
    source = f"/v1/projects/{editor['project_id']}/source"
    current = data(client.get(source, params={"path": "mcp.json"}))
    save_source(client, {**latest, "revision": current["revision"]}, definition)
    second = data(client.post(f"/v1/applications/{app['id']}/mcp/project"))
    assert second["url"] == first["url"] and second["version"] == 2
    assert (
        data(client.get(f"/v1/applications/{app['id']}"))["tools"][0]["description"]
        == "Updated description"
    )


def test_editor_provisions_legacy_mcp_and_enforces_owner_access(projects):
    client = projects
    from types import SimpleNamespace

    app_id = create(client)
    assert data(client.get(f"/v1/applications/{app_id}"))["project_id"] is None
    editor = data(client.post(f"/v1/applications/{app_id}/editor"))
    assert editor["project_id"]
    client.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id="other")
    assert client.post(f"/v1/applications/{app_id}/editor").status_code == 404
    assert client.post(f"/v1/applications/{app_id}/mcp/project").status_code == 404


def test_invalid_project_definition_stays_editable_and_cannot_publish(projects):
    client = projects
    app = create_mcp(client)
    editor = data(client.post(f"/v1/applications/{app['id']}/editor"))
    save_source(client, editor, "{broken")
    assert data(client.post(f"/v1/applications/{app['id']}/editor"))["content"] == "{broken"
    assert client.post(f"/v1/applications/{app['id']}/mcp/project").status_code == 422
    assert data(client.get(f"/v1/applications/{app['id']}"))["mcp_version"] == 0


def test_conversation_creation_is_bound_to_mcp_project(projects):
    client = projects
    response = client.post("/v1/chats", json={"title": "Create query MCP"})
    assert response.status_code == 201
    chat_id = response.json()["data"]["chat_id"]
    app = data(
        client.post(
            "/v1/internal/applications/operation",
            json={
                "user_id": "owner",
                "chat_id": chat_id,
                "action": "create",
                "payload": {"title": "查询 MCP", "kind": "mcp"},
            },
        )
    )
    editor = data(client.post(f"/v1/applications/{app['id']}/editor"))
    assert editor["chat_id"] == chat_id
    chat = data(client.get(f"/v1/chats/{chat_id}"))
    assert chat["project_id"] == editor["project_id"]
    assert chat["metadata"]["site_chat"] is True


def test_management_publication_does_not_overwrite_unpublished_project_draft(projects):
    client = projects
    app = create_mcp(client)
    table(client, app["id"])
    editor = data(client.post(f"/v1/applications/{app['id']}/editor"))
    draft = {
        **editor["definition"],
        "tools": [mcp_tool("draft_query", filters=())],
    }
    save_source(client, editor, draft)
    result = client.post(
        f"/v1/applications/{app['id']}/mcp",
        json={"tools": [mcp_tool("another_query", filters=())]},
    )
    assert result.status_code == 409
    preserved = data(client.post(f"/v1/applications/{app['id']}/editor"))
    assert preserved["definition"] == draft
    assert preserved["published_definition"]["version"] == 0
