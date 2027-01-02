"""A turn's settlement card, and changes to it, are for those who can open the conversation."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes.v1 import evolution, memories
from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.models import ChatMessage, ChatSession, UserShadow
from core.evolution.constants import METADATA_KEY
from core.evolution.settlement import settlement_store
from core.memory import outbox
from core.memory.context import MemoryContext
from tests.db_support import patch_session_local, session_factory

_CARD = {"state": "settled", "gain": 1, "entries": [{"handle": "h", "text": "私人记忆"}]}


@pytest.fixture
def client(db_session, monkeypatch):
    factory = session_factory(db_session.get_bind())
    patch_session_local(monkeypatch, factory, settlement_store)
    for user_id in ("owner", "stranger"):
        db_session.add(UserShadow(user_id=user_id, user_center_id=user_id, username=user_id))
    db_session.flush()
    db_session.add(ChatSession(chat_id="c1", user_id="owner", title="t"))
    db_session.flush()
    db_session.add(
        ChatMessage(message_id="m1", chat_id="c1", role="assistant", content="x", extra_data={METADATA_KEY: _CARD})
    )
    db_session.commit()

    async def ok(*_args, **_kwargs):
        return True

    async def context(_memory_id, user_id):
        return MemoryContext(user_id=user_id)

    monkeypatch.setattr(memories, "profile_delete_field", ok)
    monkeypatch.setattr(memories, "delete_graph_relation", ok)
    monkeypatch.setattr(memories, "delete_memory", ok)
    monkeypatch.setattr(memories, "authorized_memory_context", context)
    app = FastAPI()
    app.include_router(evolution.router)
    app.include_router(memories.router)

    def as_user(user_id):
        app.dependency_overrides[get_current_user] = lambda: UserContext(user_id=user_id, user_center_id=user_id, username=user_id)
        return TestClient(app)

    as_user.card = lambda: settlement_store.load_summary("m1")
    return as_user


def test_a_card_is_read_only_by_those_who_can_open_the_conversation(client):
    assert client("owner").get("/v1/evolution/turns/m1").json()["data"] == _CARD
    # Looks like a turn that has not settled, so it does not confirm the message exists.
    pending = {"state": "pending", "mechanisms": []}
    assert client("stranger").get("/v1/evolution/turns/m1").json()["data"] == {"message_id": "m1", **pending}
    assert client("owner").get("/v1/evolution/turns/none").json()["data"] == {"message_id": "none", **pending}


@pytest.mark.parametrize("url", ["/v1/memories/h?", "/v1/memories/graph/h?", "/v1/memories/profile/field?key=h&"])
def test_deleting_a_memory_edits_only_ones_own_card(client, url):
    for user_id, left in (("stranger", 1), ("owner", 0)):
        response = client(user_id).delete(f"{url}message_id=m1")
        assert response.status_code == 200 and response.json()["data"] == {"deleted": "h"}
        assert len(client.card()["entries"]) == left


@pytest.mark.parametrize(
    ("url", "job", "body"),
    [
        ("/v1/memories/h", "enqueue_memory_edit_job", {"text": "新"}),
        ("/v1/memories/profile/field", "enqueue_profile_edit_job", {"key": "h", "text": "新"}),
    ],
)
def test_editing_a_memory_updates_only_ones_own_card(client, monkeypatch, url, job, body):
    named = []

    async def succeeded(_job_id):
        return {"status": "succeeded"}

    monkeypatch.setattr(outbox, job, lambda ctx, *_a, **_k: named.append(ctx.message_id) or "job")
    monkeypatch.setattr(outbox, "consume_outbox_job", succeeded)
    for user_id in ("stranger", "owner"):
        assert client(user_id).patch(url, json={**body, "message_id": "m1"}).status_code == 200
    assert named == [None, "m1"]
