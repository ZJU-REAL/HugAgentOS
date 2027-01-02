"""Side chats: hidden child conversations opened from a passage of a parent chat."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from api.middleware.error_handler import setup_error_handlers
from api.routes.v1 import chat_shares
from api.routes.v1.chat_forks import router as forks_router
from api.routes.v1.chats import router as chats_router
from api.routes.v1.side_chats import router as side_chats_router
from core.agent.context import compaction as C
from core.agent.context.additions.parent_background import (
    PARENT_CONTEXT_HEADER,
    split_parent_background,
)
from core.chat.admission.sequencer import ChatSequencer
from core.chat.admission.session_context import ensure_chat_session, load_session_messages
from core.chat.evaluation.feedback import pending_evaluations
from core.chat.service import ChatService
from core.chat.sessions.references import list_referencable_sessions
from core.chat.sessions.side_chats import SideChatError, SideChatService
from core.chat.sessions.sidebar_status import sidebar_run_statuses
from core.foundation.auth.backend import get_current_user
from core.foundation.db.constants import SIDE_CHAT_PREFIX
from core.foundation.db.engine import get_db
from core.foundation.db.models import (
    ChatCompactionState,
    ChatMessage,
    ChatRun,
    ChatSession,
    UserShadow,
)
from core.foundation.db.repository.chat_search import search_sessions
from core.foundation.harness.constants import KIND_COMPACTION
from core.foundation.infra.exceptions import BadRequestError
from core.foundation.infra.time import utc_now
from core.runs.control import list_active_runs_for_user
from core.workspace.projects.base import BaseProjectService as ProjectService
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from tests.db_support import file_engine, share_factory
from tests.http_support import make_user

QUOTE = {"text": "Violet is the answer", "source": {"kind": "message", "ts": 1700000000000}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "side.db", timeout=15)
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        db.add_all(
            [
                UserShadow(user_id="owner", username="Owner"),
                UserShadow(user_id="other", username="Other"),
            ]
        )
        db.add(
            ChatSession(
                chat_id="parent",
                user_id="owner",
                title="Parent chat",
                extra_data={"agent_id": "agent_1", "model_name": "m1", "plan_progress": {"x": 1}},
                next_message_seq=5,
            )
        )
        db.flush()
        db.add_all(
            [
                ChatMessage(
                    message_id="u1",
                    chat_id="parent",
                    chat_seq=1,
                    role="user",
                    content="Remember violet",
                ),
                ChatMessage(
                    message_id="a1",
                    chat_id="parent",
                    chat_seq=2,
                    role="assistant",
                    content="Violet is the answer.",
                ),
                ChatMessage(
                    message_id="u2",
                    chat_id="parent",
                    chat_seq=3,
                    role="user",
                    content="Future secret question",
                ),
                ChatMessage(
                    message_id="a2",
                    chat_id="parent",
                    chat_seq=4,
                    role="assistant",
                    content="Future secret answer",
                ),
            ]
        )
        db.commit()

    def database():
        with sessions() as db:
            yield db

    user = make_user("owner", username="Owner")
    app = FastAPI()
    setup_error_handlers(app)
    for r in (side_chats_router, forks_router, chats_router):
        app.include_router(r)
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: user
    share_factory(monkeypatch, sessions)
    with TestClient(app) as client:
        yield client, sessions, user
    engine.dispose()


def create(client, parent="parent", **params):
    return client.post(
        f"/v1/chats/{parent}/side-chats",
        json={"request_id": str(uuid4()), "quote": QUOTE, **params},
    )


def _create_id(client, parent="parent", **params) -> str:
    return create(client, parent=parent, **params).json()["data"]["chat_id"]


def _add_side_message(sessions, chat_id, role, content):
    with sessions() as db:
        ChatService(db).add_message(chat_id=chat_id, role=role, content=content)


def _seed_checkpoint(sessions, *, covered_seq: int, replacement_history: list[dict]):
    with sessions() as db:
        db.add(
            ChatMessage(
                chat_id="parent",
                message_id="ckpt",
                chat_seq=5,
                role="system",
                content="summary",
                extra_data={
                    "kind": KIND_COMPACTION,
                    "covered_seq": covered_seq,
                    "replacement_history": replacement_history,
                },
            )
        )
        db.flush()
        db.add(
            ChatCompactionState(
                chat_id="parent",
                active_checkpoint_id="ckpt",
                covered_seq=covered_seq,
                checkpoint_version=1,
            )
        )
        db.commit()


def test_create_returns_contract_and_is_idempotent(env):
    client, sessions, _ = env
    request_id = str(uuid4())
    first = create(client, request_id=request_id, anchor_message_id="a1")
    assert first.status_code == 201, first.text
    data = first.json()["data"]
    assert set(data) == {
        "chat_id",
        "parent_chat_id",
        "title",
        "anchor_message_id",
        "anchor_seq",
        "quote",
        "message_count",
        "running",
        "created_at",
        "updated_at",
        "last_message_at",
    }
    assert data["chat_id"].startswith(SIDE_CHAT_PREFIX)
    assert (data["parent_chat_id"], data["anchor_message_id"], data["anchor_seq"]) == (
        "parent",
        "a1",
        2,
    )
    assert (
        data["quote"],
        data["title"],
        data["message_count"],
        data["running"],
        data["last_message_at"],
    ) == (QUOTE, "Violet is the answer", 0, False, None)

    retry = create(client, request_id=request_id, anchor_message_id="a1")
    assert retry.status_code == 201 and retry.json()["data"]["chat_id"] == data["chat_id"]
    conflict = create(client, request_id=request_id, anchor_message_id="u1")
    assert (
        conflict.status_code == 409
        and conflict.json()["detail"]["code"] == "side_chat_request_conflict"
    )

    with sessions() as db:
        side = db.get(ChatSession, data["chat_id"])
        assert (
            side.parent_chat_id,
            side.extra_data["agent_id"],
            side.extra_data["model_name"],
        ) == ("parent", "agent_1", "m1")
        assert (
            "plan_progress" not in side.extra_data and side.extra_data["title_manually_set"] is True
        )
        assert (
            db.query(ChatMessage).filter_by(chat_id=data["chat_id"]).count() == 0
            and db.query(ChatSession).count() == 2
        )


def test_default_anchor_skips_reply_of_running_writer(env):
    client, sessions, _ = env
    assert create(client).json()["data"]["anchor_message_id"] == "a2"
    with sessions() as db:
        db.add(
            ChatRun(
                run_id="active",
                chat_id="parent",
                user_id="owner",
                message_id="a2",
                user_message_id="u2",
                status="running",
                user_chat_seq=3,
                assistant_chat_seq=4,
                writer_slot="main",
            )
        )
        db.commit()
    assert create(client).json()["data"]["anchor_message_id"] == "a1"
    bad = create(client, anchor_message_id="a2")
    assert bad.status_code == 409 and bad.json()["detail"]["code"] == "side_chat_anchor_invalid"
    assert create(client, anchor_message_id="u1").json()["data"]["anchor_seq"] == 1


def test_empty_parent_and_invalid_parents_are_refused(env):
    client, sessions, user = env
    with sessions() as db:
        db.add_all(
            [
                ChatSession(chat_id="empty", user_id="owner", title="Empty"),
                ChatSession(chat_id="internal_bg", user_id="owner", title="bg"),
                ChatSession(chat_id="pa_chat_x", user_id="owner", title="pa"),
            ]
        )
        db.commit()
    empty = create(client, parent="empty")
    assert empty.status_code == 409 and empty.json()["detail"]["code"] == "side_chat_empty"
    assert create(client, parent="missing").json()["detail"]["code"] == "chat_not_found"
    assert create(client, parent="pa_chat_x").status_code == 404
    bg = create(client, parent="internal_bg")
    assert bg.status_code == 409 and bg.json()["detail"]["code"] == "side_chat_parent_invalid"
    nested = create(client, parent=_create_id(client))
    assert (
        nested.status_code == 409 and nested.json()["detail"]["code"] == "side_chat_parent_invalid"
    )

    user.user_id = "other"
    assert (
        create(client).status_code == 404
        and client.get("/v1/chats/parent/side-chats").status_code == 404
    )


def test_side_chats_are_hidden_from_ordinary_listings(env):
    client, sessions, _ = env
    side_id = _create_id(client, quote={"text": "Violet hidden"})
    _add_side_message(sessions, side_id, "user", "Violet question")
    _add_side_message(sessions, side_id, "assistant", "Violet reply")
    with sessions() as db:
        reply = db.query(ChatMessage).filter_by(chat_id=side_id, role="assistant").one()
        now = utc_now()
        db.add_all(
            [
                ChatRun(
                    run_id="side_done",
                    chat_id=side_id,
                    user_id="owner",
                    message_id=reply.message_id,
                    status="completed",
                    request_payload={"mode_slug": "standard"},
                    created_at=now - timedelta(minutes=2),
                    completed_at=now,
                    updated_at=now,
                ),
                ChatRun(
                    run_id="side_live",
                    chat_id=side_id,
                    user_id="owner",
                    message_id="m_live",
                    status="running",
                ),
            ]
        )
        db.commit()

    assert [item["chat_id"] for item in client.get("/v1/chats").json()["data"]["items"]] == [
        "parent"
    ]
    with sessions() as db:
        assert side_id not in {
            row["session"].chat_id for row in search_sessions(db, "owner", "Violet", scope="all")[0]
        }
        assert side_id not in {s.chat_id for s in list_referencable_sessions(db, "owner")}
        assert side_id not in {row["chat_id"] for row in sidebar_run_statuses(db, "owner")}
        assert side_id not in pending_evaluations(db, "owner")["chat_ids"]
    live, recent = list_active_runs_for_user("owner", recent_seconds=600)
    assert side_id not in {run.chat_id for run in live} and side_id not in recent


def test_reachable_by_id_and_deletable_without_touching_parent(env):
    client, sessions, _ = env
    side_id = _create_id(client)
    _add_side_message(sessions, side_id, "user", "side question")
    assert client.get(f"/v1/chats/{side_id}").status_code == 200
    assert [
        m["content"] for m in client.get(f"/v1/chats/{side_id}/messages").json()["data"]["items"]
    ] == ["side question"]
    assert client.delete(f"/v1/chats/{side_id}").status_code == 204
    assert client.get("/v1/chats/parent/side-chats").json()["data"]["items"] == []
    with sessions() as db:
        assert (
            db.get(ChatSession, "parent").deleted_at is None
            and db.query(ChatMessage).filter_by(chat_id="parent").count() == 4
        )


def test_deleting_parent_cascades_to_side_chats(env):
    client, sessions, _ = env
    side_id = _create_id(client)
    with sessions() as db:
        db.add(ChatSession(chat_id="unrelated", user_id="owner", title="Other"))
        db.commit()
    assert client.delete("/v1/chats/parent").status_code == 204
    with sessions() as db:
        assert (
            db.get(ChatSession, side_id).deleted_at is not None
            and db.get(ChatSession, "unrelated").deleted_at is None
        )
    assert client.get(f"/v1/chats/{side_id}").status_code == 404


def test_turn_history_has_parent_background_only_up_to_anchor(env):
    client, sessions, _ = env
    side_id = _create_id(client, anchor_message_id="a1")
    _add_side_message(sessions, side_id, "user", "What does violet mean?")
    with sessions() as db:
        history = load_session_messages(ChatService(db), side_id, "owner")
        assert history[0]["role"] == "user"
        background = history[0]["content"]
        assert background.startswith("以下是主对话截至提问点的上下文")
        assert "Remember violet" in background and "Violet is the answer." in background
        assert (
            "Future secret" not in background and history[-1]["content"] == "What does violet mean?"
        )
        parent_history = str(load_session_messages(ChatService(db), "parent", "owner"))
        assert (
            "What does violet mean?" not in parent_history and "以下是主对话" not in parent_history
        )
        assert db.query(ChatMessage).filter_by(chat_id="parent").count() == 4


def test_parent_background_is_read_live_and_degrades_on_access_loss(env):
    client, sessions, _ = env
    side_id = _create_id(client, anchor_message_id="a1")
    _add_side_message(sessions, side_id, "user", "side question")
    with sessions() as db:
        db.get(ChatMessage, "a1").content = "Violet, edited later."
        db.commit()
        assert (
            "Violet, edited later."
            in load_session_messages(ChatService(db), side_id, "owner")[0]["content"]
        )
    with sessions() as db:
        db.get(ChatSession, "parent").user_id = "other"
        db.commit()
        assert [
            row["content"] for row in load_session_messages(ChatService(db), side_id, "owner")
        ] == ["side question"]


def test_stream_cannot_mint_a_side_chat_implicitly(env):
    client, sessions, _ = env
    forged = SIDE_CHAT_PREFIX + uuid4().hex
    with sessions() as db:
        with pytest.raises(HTTPException) as raised:
            ensure_chat_session(ChatService(db), forged, "owner", "hello")
        assert raised.value.status_code == 404 and db.get(ChatSession, forged) is None
    side_id = _create_id(client)
    with sessions() as db:
        assert ensure_chat_session(ChatService(db), side_id, "owner", "hello").chat_id == side_id


def test_side_chats_cannot_be_forked_or_shared(env, monkeypatch):
    client, sessions, _ = env
    side_id = _create_id(client)
    _add_side_message(sessions, side_id, "user", "q")
    _add_side_message(sessions, side_id, "assistant", "a")
    forked = client.post(f"/v1/chats/{side_id}/fork", json={"request_id": str(uuid4())})
    assert forked.status_code == 409 and forked.json()["detail"]["code"] == "fork_source_invalid"
    request = chat_shares.CreateChatShareRequest(
        chat_id=side_id, items=[{"role": "user", "content": "q"}]
    )
    with pytest.raises(BadRequestError):
        asyncio.run(
            chat_shares.create_chat_share(request, user=make_user("owner", username="Owner"))
        )


@pytest.mark.parametrize(
    ("covered_seq", "replacement_history", "present", "absent"),
    [
        pytest.param(
            1,
            [{"role": "user", "content": "Summary of turn one"}],
            ("Summary of turn one", "Violet is the answer."),
            ("Remember violet", "Future secret"),
            id="replaces_covered_rows",
        ),
        pytest.param(
            4,
            [
                {"role": "user", "content": C.SUMMARY_PREFIX + "\nSummary of everything"},
                {"role": "user", "content": "Future secret question"},
                {"role": "assistant", "content": "Future secret answer"},
            ],
            ("Summary of everything",),
            ("Future secret",),
            id="past_anchor_keeps_only_summary",
        ),
    ],
)
def test_parent_checkpoint_background_filtering(
    env, covered_seq, replacement_history, present, absent
):
    client, sessions, _ = env
    side_id = _create_id(client, anchor_message_id="a1")
    _seed_checkpoint(sessions, covered_seq=covered_seq, replacement_history=replacement_history)
    with sessions() as db:
        background = load_session_messages(ChatService(db), side_id, "owner")[0]["content"]
    assert all(t in background for t in present) and not any(t in background for t in absent)


def test_only_parent_owner_can_open_side_chat(env, monkeypatch):
    _, sessions, _ = env
    with sessions() as db:
        parent = db.get(ChatSession, "parent")
        monkeypatch.setattr(
            ChatService, "get_session_with_access", lambda self, chat_id, user_id: (parent, "read")
        )
        with pytest.raises(SideChatError) as caught:
            SideChatService(db).create("parent", "other", uuid4(), None, QUOTE)
    assert caught.value.code == "side_chat_parent_invalid"


def test_project_conversation_list_hides_side_chats(env):
    client, sessions, _ = env
    side_id = _create_id(client)
    with sessions() as db:
        db.execute(
            ChatSession.__table__.update()
            .where(ChatSession.chat_id.in_(["parent", side_id]))
            .values(project_id="proj_1")
        )
        db.commit()
        items, total = ProjectService(db).list_chats("proj_1", "owner")
    assert total == 1 and [item.get("chat_id") or item.get("id") for item in items] == ["parent"]


def test_compaction_leaves_parent_background_out():
    background = {"role": "user", "content": PARENT_CONTEXT_HEADER + "\n\n<main_conversation>x"}
    own = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}]
    assert split_parent_background([background, *own]) == (background, own)
    summary = {"role": "user", "content": "fallback summary"}
    assert split_parent_background([summary, background, *own]) == (background, [summary, *own])
    assert split_parent_background(own) == (None, own)


def test_side_chat_admits_a_run_while_parent_writer_is_running(env):
    client, sessions, _ = env
    side_id = _create_id(client)
    with sessions() as db:
        assert (
            ChatSequencer(db)
            .accept_main_run(
                chat_id="parent",
                user_id="owner",
                user_content="long task",
                request_payload={"kind": "stream"},
            )
            .run.writer_slot
            == "main"
        )
    with sessions() as db:
        assert (
            ChatSequencer(db)
            .accept_main_run(
                chat_id=side_id,
                user_id="owner",
                user_content="quick side question",
                request_payload={"kind": "stream"},
            )
            .run.chat_id
            == side_id
        )
    with sessions() as db:
        assert db.query(ChatRun).filter(ChatRun.writer_slot == "main").count() == 2
        assert (
            db.query(ChatMessage).filter_by(chat_id="parent", content="quick side question").count()
            == 0
        )
