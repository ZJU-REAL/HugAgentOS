"""HTTP lifecycle, global gate and durable execution outcome for agent keys."""

from datetime import datetime, timezone
import io

import pytest
from sqlalchemy.orm import sessionmaker

from core.foundation.db.models import AgentApiCallLog, ChatRun, UserApiKey
from core.foundation.auth.scoped_access.agent_api import begin_agent_api_call, bind_agent_api_run, list_agent_api_calls, prepare_agent_api_request
from tests.api.test_agent_api_scope import db, _key, _user
from core.chat.schemas import ChatRequest
from tests.api.conftest import http_client
from tests.db_support import share_bind
from tests.http_support import make_api_app, make_api_client, make_user


def _app(db, monkeypatch, *, user_id="owner", middleware=False):
    from api.routes.v1 import agent_api_keys, api_keys

    monkeypatch.setattr(
        agent_api_keys, "resolve_user_capabilities", lambda *_: {"can_use_api_key": True}
    )
    monkeypatch.setattr(api_keys, "resolve_user_capabilities", lambda *_: {"can_use_api_key": True})
    app = make_api_app(agent_api_keys.router, api_keys.router, db_session=db, user=make_user(user_id), monkeypatch=monkeypatch)
    if middleware:
        from api.middleware import agent_api_scope

        monkeypatch.setattr(agent_api_scope, "SessionLocal", sessionmaker(bind=db.bind))
        app.add_middleware(agent_api_scope.AgentApiScopeMiddleware)

    @app.get("/v1/config/private")
    async def private():
        # Deliberately bypasses get_current_user, as several admin gates do.
        return {"secret": "must not reach the scoped caller"}

    @app.post("/v1/agents/responses")
    async def responses(body: ChatRequest):
        return {"ok": True}

    return app


@pytest.mark.asyncio
async def test_key_lifecycle_dto_and_cross_agent_key_isolation(db, monkeypatch):
    app = _app(db, monkeypatch)
    async with http_client(app) as client:
        created = await client.post(
            "/v1/agents/ua_one/api-keys", json={"name": "App", "expires_in_days": 30}
        )
        assert created.status_code == 201
        assert created.headers["cache-control"] == "no-store"
        key = created.json()["data"]
        assert key["agent_id"] == "ua_one" and key["api_key"].startswith("sk-jx-")
        key_id = key["id"]
        listed = (await client.get("/v1/agents/ua_one/api-keys")).json()["data"]["items"]
        assert listed[0]["api_key"] is None and listed[0]["revealable"]
        assert (await client.get(f"/v1/agents/ua_two/api-keys/{key_id}/reveal")).status_code == 404
        revealed = await client.get(f"/v1/agents/ua_one/api-keys/{key_id}/reveal")
        assert revealed.json()["data"]["api_key"] == "test-only-secret"
        assert revealed.headers["cache-control"] == "no-store"
        disabled = await client.patch(
            f"/v1/agents/ua_one/api-keys/{key_id}", json={"enabled": False}
        )
        assert not disabled.json()["data"]["enabled"]
        assert (await client.delete(f"/v1/agents/ua_one/api-keys/{key_id}")).json()["data"][
            "revoked"
        ]
        assert (await client.get("/v1/agents/ua_one/api-keys")).json()["data"]["items"] == []


@pytest.mark.asyncio
async def test_personal_key_routes_exist_without_gateway_entitlement(db, monkeypatch):
    from api.routes.v1 import CE_ROUTERS

    assert ("api_keys", "router") in CE_ROUTERS
    app = _app(db, monkeypatch)
    async with http_client(app) as client:
        assert (await client.get("/v1/me/api-keys")).status_code == 200
        created = await client.post("/v1/me/api-keys", json={"name": "Global"})
        assert created.status_code == 201
        key_id = created.json()["data"]["id"]
        assert created.json()["data"]["api_key"].startswith("sk-jx-")
        assert (await client.get("/v1/me/api-keys")).json()["data"]["items"][0]["id"] == key_id


@pytest.mark.asyncio
async def test_non_owner_cannot_create_or_list_keys(db, monkeypatch):
    async with http_client(_app(db, monkeypatch, user_id="other")) as client:
        assert (await client.get("/v1/agents/ua_one/api-keys")).status_code == 403
        assert (
            await client.post("/v1/agents/ua_one/api-keys", json={"name": "App"})
        ).status_code == 403
    assert db.query(UserApiKey).count() == 0


@pytest.mark.asyncio
async def test_global_gate_cannot_be_bypassed_with_cookie_or_nonstandard_admin_dependency(
    db, monkeypatch
):
    _, token = _key(db)
    app = _app(db, monkeypatch, middleware=True)
    async with http_client(app) as client:
        headers = {"Authorization": f"Bearer {token}", "Cookie": "jx_session=admin"}
        forbidden = await client.get("/v1/config/private", headers=headers)
        assert forbidden.status_code == 403 and "secret" not in forbidden.text
        assert (await client.get("/v1/agents/ua_one/api-keys", headers=headers)).status_code == 403
        assert (
            await client.post(
                "/v1/agents/responses",
                headers=headers,
                json={"chat_id": "api-chat", "message": "Hi"},
            )
        ).status_code == 200
        assert (
            await client.get(
                "/v1/config/private", headers={"Authorization": "Bearer sk-jx-invalid"}
            )
        ).status_code == 401


@pytest.mark.parametrize("outcome", ["completed", "needs_attention"])
def test_call_records_follow_durable_run_outcome_and_preserve_revoked_key_snapshot(db, outcome):
    key, _ = _key(db)
    _, scope = prepare_agent_api_request(
        db, _user(key), ChatRequest(chat_id="api-chat", message="Hi", agent_id="ua_one")
    )
    call_id = begin_agent_api_call(db, scope, True)
    run = ChatRun(
        run_id="run",
        chat_id="api-chat",
        user_id="owner",
        message_id="reply",
        request_payload={"agent_api_scope": scope},
        status=outcome,
        completed_at=datetime.now(timezone.utc),
        usage={"prompt_tokens": 11, "completion_tokens": 7},
    )
    db.add(run)
    db.commit()
    bind_agent_api_run(db, call_id, "run")
    key.revoked_at = datetime.now(timezone.utc)
    db.commit()
    items, total = list_agent_api_calls(db, "owner", "ua_one", status=outcome)
    assert total == 1 and items[0]["status"] == outcome
    assert items[0]["total_tokens"] == 18 and items[0]["http_status"] == 200
    assert items[0]["key_name"] == "Client"
    assert list_agent_api_calls(db, "other", "ua_one")[1] == 0
    assert list_agent_api_calls(db, "owner", "ua_two")[1] == 0
    assert list_agent_api_calls(db, "owner", "ua_one", key_id="another")[1] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {
            "chat_id": "api-chat",
            "message": "secret",
            "agent_api_scope": {"owner_user_id": "another"},
        },
        {"chat_id": "api-chat", "message": "secret", "stream": "invalid"},
    ],
)
async def test_schema_rejections_are_logged_without_reading_or_saving_body(
    db, monkeypatch, payload
):
    _, token = _key(db)
    app = _app(db, monkeypatch, middleware=True)
    async with http_client(app) as client:
        response = await client.post(
            "/v1/agents/responses", json=payload, headers={"Authorization": f"Bearer {token}"}
        )
    assert response.status_code == 422
    row = db.query(AgentApiCallLog).one()
    assert row.http_status == 422 and row.error_code == "request_validation_failed"
    assert row.chat_id is None and row.run_id is None
    assert "secret" not in str(row.__dict__)


@pytest.mark.asyncio
@pytest.mark.parametrize("separator", ["  ", "\t ", " "])
async def test_bearer_whitespace_never_falls_back_to_privileged_cookie(db, monkeypatch, separator):
    _, token = _key(db)
    app = _app(db, monkeypatch, middleware=True)
    async with http_client(app) as client:
        response = await client.get(
            "/v1/config/private",
            headers={
                "Authorization": f"Bearer{separator}{token} ",
                "Cookie": "jx_session=admin",
            },
        )
    assert response.status_code == 403


def _upload_client(db, monkeypatch, tmp_path, user):
    import core.workspace.files.storage
    from api.routes.v1 import file_upload
    from core.workspace.files.storage.factory import process_state
    from core.workspace.files.storage.local import LocalStorageBackend

    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
    storage = LocalStorageBackend()
    monkeypatch.setattr(process_state(), "storage_instance", storage)
    monkeypatch.setattr(core.workspace.files.storage, "get_storage", lambda: storage)
    return make_api_client(file_upload.router, db_session=db, user=user)


def test_first_turn_upload_creates_the_keys_session_and_is_readable(db, monkeypatch, tmp_path):
    from core.foundation.auth.scoped_access.agent_api import make_agent_api_scope
    from core.chat.schemas import AttachmentItem
    from core.foundation.db.models import Artifact, ChatSession
    from core.agent.api_access.scope import artifact_in_scope, parse_api_scope

    key, _ = _key(db)
    user = _user(key)
    client = _upload_client(db, monkeypatch, tmp_path, user)
    response = client.post(
        "/v1/file/upload", data={"chat_id": "cn-first"},
        files={"file": ("table.xlsx", io.BytesIO(b"bytes"), "application/octet-stream")},
    )
    assert response.status_code == 200, response.text
    file_id = response.json()["file_id"]
    db.expire_all()
    assert db.get(ChatSession, "cn-first").extra_data["agent_api_scope"]["api_key_id"] == key.id
    artifact = db.get(Artifact, file_id)
    assert (artifact.chat_id, artifact.extra_data["agent_api_key_id"]) == ("cn-first", key.id)

    share_bind(monkeypatch, db.bind)
    scope = parse_api_scope(
        make_agent_api_scope(user, "cn-first"), owner_user_id="owner",
        chat_id="cn-first", agent_id=key.agent_id,
    )
    assert artifact_in_scope(file_id, scope)
    # The first message reuses the session the upload created and may attach the file.
    request = ChatRequest(
        chat_id="cn-first", message="Read it", agent_id=key.agent_id,
        attachments=[AttachmentItem(name="table.xlsx", file_id=file_id)],
    )
    assert prepare_agent_api_request(db, user, request)[1]["chat_id"] == "cn-first"


def test_upload_cannot_attach_to_another_scopes_chat(db, monkeypatch, tmp_path):
    from core.foundation.db.models import Artifact, ChatSession

    db.add(ChatSession(chat_id="owner-chat", user_id="owner", title="Private"))
    db.commit()
    other, _ = _key(db, agent_id="ua_two")
    prepare_agent_api_request(
        db, _user(other), ChatRequest(chat_id="other-chat", message="Hi", agent_id="ua_two")
    )
    client = _upload_client(db, monkeypatch, tmp_path, _user(_key(db)[0]))
    for chat_id in ("owner-chat", "other-chat"):
        response = client.post(
            "/v1/file/upload", data={"chat_id": chat_id},
            files={"file": ("a.txt", io.BytesIO(b"x"), "text/plain")},
        )
        assert response.status_code == 403
    assert db.query(Artifact).count() == 0


@pytest.mark.parametrize("where", ["unbound", "owner_chat", "other_key_chat", "other_chat_same_key", "deleted", "missing"])
def test_attachments_outside_the_keys_session_are_rejected(db, where):
    from fastapi import HTTPException
    from core.chat.schemas import AttachmentItem
    from core.foundation.db.models import Artifact, ChatSession

    key, _ = _key(db)
    user = _user(key)
    other, _ = _key(db, agent_id="ua_two")
    prepare_agent_api_request(db, _user(other), ChatRequest(chat_id="other-chat", message="Hi", agent_id="ua_two"))
    prepare_agent_api_request(db, user, ChatRequest(chat_id="mine-old", message="Hi", agent_id=key.agent_id))
    db.add(ChatSession(chat_id="owner-chat", user_id="owner", title="Private"))
    chat_id = {
        "unbound": None, "owner_chat": "owner-chat", "other_key_chat": "other-chat",
        "other_chat_same_key": "mine-old", "deleted": "mine",
    }.get(where)
    if where != "missing":
        db.add(Artifact(
            artifact_id="art-x", user_id="owner", chat_id=chat_id, type="document", title="secret.txt",
            filename="secret.txt", size_bytes=1, mime_type="text/plain", storage_key="k",
            deleted_at=datetime.now(timezone.utc) if where == "deleted" else None,
        ))
    db.commit()
    request = ChatRequest(
        chat_id="mine", message="Read it", agent_id=key.agent_id,
        attachments=[AttachmentItem(name="secret.txt", file_id="art-x")],
    )
    with pytest.raises(HTTPException) as exc:
        prepare_agent_api_request(db, user, request)
    assert exc.value.detail == {"code": "api_attachment_out_of_scope"}
    record = db.query(AgentApiCallLog).filter(AgentApiCallLog.error_code == "api_attachment_out_of_scope").one()
    assert record.status == "failed"
