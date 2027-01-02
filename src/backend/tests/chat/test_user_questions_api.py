"""HTTP seam tests for pending user-question recovery and answers."""

import asyncio
from types import SimpleNamespace

import core.foundation.db.engine as db_engine
import core.chat.service as chat_services_ChatService_module
import httpx
import pytest
from api.routes.v1 import chats
from core.agent.interaction import user_questions
from tests.http_support import make_api_app

_QUESTION = {
    "id": "scope",
    "question": "修改范围？",
    "options": [
        {"label": "仅当前页面"},
        {"label": "全部页面"},
    ],
}


@pytest.fixture
def api_app(monkeypatch):
    from core.foundation.infra.ephemeral import LocalEphemeralState
    from core.agent.interaction import store as interaction_store
    state = LocalEphemeralState()
    monkeypatch.setattr(interaction_store, "get_ephemeral_state", lambda: state)
    class FakeChatService:
        def __init__(self, _db):
            pass

        def get_session(self, chat_id, user_id):
            if chat_id == "owned-chat" and user_id == "owner":
                return object()
            return None

        def owned_session_ids(self, chat_ids, user_id):
            return {cid for cid in chat_ids if self.get_session(cid, user_id) is not None}

    monkeypatch.setattr(chat_services_ChatService_module, "ChatService", FakeChatService)
    app = make_api_app(chats.router, user=lambda: SimpleNamespace(user_id='owner'), overrides={db_engine.get_db: lambda: object()})
    return app


def _ask(questions):
    return asyncio.create_task(
        user_questions.ask(chat_id="owned-chat", questions=questions, interactive=True, timeout=10)
    )


def _http(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def pending_request(waiting):
    async with asyncio.timeout(5):
        while not (pending := await user_questions.get_all_pending_shared("owned-chat")):
            if waiting.done():
                await waiting
                raise AssertionError("Question finished before becoming pending")
            await asyncio.sleep(0.01)
    return pending[0]


@pytest.mark.asyncio
async def test_pending_recovery_answer_validation_and_first_claimant(api_app):
    waiting = _ask([_QUESTION])
    pending = await pending_request(waiting)
    request_id = pending["request_id"]

    async with _http(api_app) as client:
        recovered = await client.get("/v1/chats/owned-chat/pending-user-questions")
        assert recovered.status_code == 200
        assert recovered.json()["data"]["requests"][0]["request_id"] == request_id

        listed = await client.get("/v1/chats/pending-user-questions")
        assert listed.status_code == 200
        assert listed.json()["data"]["items"][0]["chat_id"] == "owned-chat"

        invalid = await client.post(
            f"/v1/chats/owned-chat/user-questions/{request_id}/answer",
            json={"answers": [{"id": "scope", "selected": ["unknown"]}]},
        )
        assert invalid.status_code == 400
        assert user_questions.has_pending("owned-chat") is True

        answered = await client.post(
            f"/v1/chats/owned-chat/user-questions/{request_id}/answer",
            json={"answers": [{"id": "scope", "selected": ["option_1"]}]},
        )
        assert answered.status_code == 200
        assert answered.json()["data"] == {"ok": True, "outcome": "answered"}

        duplicate = await client.post(
            f"/v1/chats/owned-chat/user-questions/{request_id}/answer",
            json={"answers": [{"id": "scope", "selected": ["option_2"]}]},
        )
        assert duplicate.status_code == 200
        assert duplicate.json()["data"]["stale"] is True

        unauthorized = await client.post(
            f"/v1/chats/not-owned/user-questions/{request_id}/answer",
            json={"answers": [{"id": "scope", "selected": ["option_1"]}]},
        )
        assert unauthorized.status_code == 404

        empty = await client.get("/v1/chats/owned-chat/pending-user-questions")
        assert empty.json()["data"]["requests"] == []

    result = await asyncio.wait_for(waiting, timeout=1)
    assert result["status"] == "answered"
    assert result["answers"][0]["selected_labels"] == ["仅当前页面"]


@pytest.mark.asyncio
async def test_cancel_endpoint_resolves_wait_authoritatively(api_app):
    waiting = _ask([_QUESTION])
    request_id = (await pending_request(waiting))["request_id"]

    async with _http(api_app) as client:
        response = await client.post(
            f"/v1/chats/owned-chat/user-questions/{request_id}/cancel",
        )
        assert response.status_code == 200
        assert response.json()["data"] == {"ok": True, "outcome": "cancelled"}

    assert (await waiting) == {"status": "cancelled", "answers": []}


@pytest.mark.asyncio
async def test_four_question_round_is_answerable(api_app):
    # The answer body used to carry its own ``max_length=3`` while the tool
    # accepted any number of questions, so a fourth question could be asked
    # but never answered (422 "at most 3 items"). The body cap now comes from
    # the same domain constant the request itself is validated against.
    questions = [
        {"id": f"q{index}", "question": f"问题 {index}？", "options": [{"label": "是"}]}
        for index in range(4)
    ]
    waiting = _ask(questions)
    request_id = (await pending_request(waiting))["request_id"]

    async with _http(api_app) as client:
        answered = await client.post(
            f"/v1/chats/owned-chat/user-questions/{request_id}/answer",
            json={
                "answers": [{"id": item["id"], "selected": ["option_1"]} for item in questions],
            },
        )
        assert answered.status_code == 200

    result = await asyncio.wait_for(waiting, timeout=1)
    assert [answer["id"] for answer in result["answers"]] == [item["id"] for item in questions]
