"""One request with an API key is authorized once, and again when the first answer is old."""

import pytest
from api.middleware.agent_api_scope import AgentApiScopeMiddleware
from core.foundation.auth import backend
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

KEY = "sk-jx-one"


@pytest.fixture
def client(monkeypatch, memory_sessions):
    calls = []

    def resolve(token, _db):
        calls.append(token)
        if token != KEY:
            return None
        return backend.UserContext(user_id="u1", user_center_id="c1", username="n", api_key_id="k")

    monkeypatch.setattr(backend, "_resolve_api_key_context", resolve)
    app = FastAPI()

    @app.get("/me")
    def me(user=Depends(backend.get_current_user)):
        return {"user_id": user.user_id, "key": user.api_key_id}

    app.add_middleware(AgentApiScopeMiddleware)
    with TestClient(app) as test_client:
        test_client.calls = calls
        yield test_client


def _get(client, key=KEY):
    return client.get("/me", headers={"Authorization": f"Bearer {key}"})


def test_the_route_reuses_the_middleware_answer(client):
    assert _get(client).json() == {"user_id": "u1", "key": "k"}
    assert client.calls == [KEY]
    _get(client)
    assert client.calls == [KEY, KEY]  # never across requests


def test_an_old_answer_is_checked_again(client, monkeypatch):
    monkeypatch.setattr(backend, "_API_KEY_REUSE_S", 0.0)
    assert _get(client).status_code == 200
    assert client.calls == [KEY, KEY]


def test_an_unknown_key_is_refused_with_the_same_envelope(client):
    reply = _get(client, "sk-jx-other")
    assert reply.status_code == 401
    body = reply.json()
    assert (body["code"], body["message"], body["data"]) == (
        30002,
        "Invalid or expired API key",
        {},
    )
