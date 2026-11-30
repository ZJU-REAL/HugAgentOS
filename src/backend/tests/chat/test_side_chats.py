"""Side chats: hidden child conversations opened from a passage of a parent chat.

Contract through HTTP (create / list / messages / delete), the ordinary listings that must
not show them, and the history a side chat's turn sees (parent background up to the anchor).
"""

from datetime import timedelta
from uuid import uuid4

import pytest
from core.auth.backend import UserContext, get_current_user
from core.chat.service import ChatService
from core.db.engine import Base, get_db
from core.db.models import ChatMessage, ChatRun, ChatSession, UserShadow
from core.db.reserved_chats import SIDE_CHAT_PREFIX
from core.infra.time import utc_now
from api.middleware.error_handler import setup_error_handlers
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory

QUOTE = {"text": "Violet is the answer", "source": {"kind": "message", "ts": 1700000000000}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    from api.routes.v1.chat_forks import router as forks_router
    from api.routes.v1.chats import router as chats_router
    from api.routes.v1.side_chats import router

    engine = create_engine(
        f"sqlite:///{tmp_path / 'side.db'}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        db.add_all([UserShadow(user_id="owner", username="Owner"),
                    UserShadow(user_id="other", username="Other")])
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
                ChatMessage(message_id="u1", chat_id="parent", chat_seq=1, role="user",
                            content="Remember violet"),
                ChatMessage(message_id="a1", chat_id="parent", chat_seq=2, role="assistant",
                            content="Violet is the answer."),
                ChatMessage(message_id="u2", chat_id="parent", chat_seq=3, role="user",
                            content="Future secret question"),
                ChatMessage(message_id="a2", chat_id="parent", chat_seq=4, role="assistant",
                            content="Future secret answer"),
            ]
        )
        db.commit()

    def database():
        with sessions() as db:
            yield db

    user = UserContext(user_id="owner", user_center_id="owner", username="Owner")
    app = FastAPI()
    setup_error_handlers(app)
    app.include_router(router)
    app.include_router(forks_router)
    app.include_router(chats_router)
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: user
    share_factory(monkeypatch, sessions)
    with TestClient(app) as client:
        yield client, sessions, user
    engine.dispose()


def create(client, parent="parent", **params):
    body = {"request_id": str(uuid4()), "quote": QUOTE, **params}
    return client.post(f"/v1/chats/{parent}/side-chats", json=body)


def _add_side_message(sessions, chat_id, role, content):
    with sessions() as db:
        ChatService(db).add_message(chat_id=chat_id, role=role, content=content)


def test_create_returns_contract_and_is_idempotent(env):
    client, sessions, _ = env
    request_id = str(uuid4())
    first = create(client, request_id=request_id, anchor_message_id="a1")
    assert first.status_code == 201, first.text
    data = first.json()["data"]
    assert set(data) == {
        "chat_id", "parent_chat_id", "title", "anchor_message_id", "anchor_seq", "quote",
        "message_count", "running", "created_at", "updated_at", "last_message_at",
    }
    assert data["chat_id"].startswith(SIDE_CHAT_PREFIX)
    assert data["parent_chat_id"] == "parent"
    assert data["anchor_message_id"] == "a1" and data["anchor_seq"] == 2
    assert data["quote"] == QUOTE
    assert data["title"] == "Violet is the answer"
    assert data["message_count"] == 0 and data["running"] is False
    assert data["last_message_at"] is None

    retry = create(client, request_id=request_id, anchor_message_id="a1")
    assert retry.status_code == 201
    assert retry.json()["data"]["chat_id"] == data["chat_id"]
    conflict = create(client, request_id=request_id, anchor_message_id="u1")
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "side_chat_request_conflict"

    with sessions() as db:
        side = db.get(ChatSession, data["chat_id"])
        assert side.parent_chat_id == "parent"
        # Preferences inherited, task state not; no messages copied; no auto-title.
        assert side.extra_data["agent_id"] == "agent_1"
        assert side.extra_data["model_name"] == "m1"
        assert "plan_progress" not in side.extra_data
        assert side.extra_data["title_manually_set"] is True
        assert db.query(ChatMessage).filter_by(chat_id=data["chat_id"]).count() == 0
        assert db.query(ChatSession).count() == 2


def test_default_anchor_skips_reply_of_running_writer(env):
    client, sessions, _ = env
    assert create(client).json()["data"]["anchor_message_id"] == "a2"
    with sessions() as db:
        db.add(ChatRun(run_id="active", chat_id="parent", user_id="owner", message_id="a2",
                       user_message_id="u2", status="running", user_chat_seq=3,
                       assistant_chat_seq=4, writer_slot="main"))
        db.commit()
    assert create(client).json()["data"]["anchor_message_id"] == "a1"
    bad = create(client, anchor_message_id="a2")
    assert bad.status_code == 409 and bad.json()["detail"]["code"] == "side_chat_anchor_invalid"
    # A settled user message may anchor too: the passage can come from it.
    assert create(client, anchor_message_id="u1").json()["data"]["anchor_seq"] == 1


def test_empty_parent_and_invalid_parents_are_refused(env):
    client, sessions, user = env
    with sessions() as db:
        db.add(ChatSession(chat_id="empty", user_id="owner", title="Empty"))
        db.add(ChatSession(chat_id="internal_bg", user_id="owner", title="bg"))
        db.add(ChatSession(chat_id="pa_chat_x", user_id="owner", title="pa"))
        db.commit()
    empty = create(client, parent="empty")
    assert empty.status_code == 409 and empty.json()["detail"]["code"] == "side_chat_empty"
    assert create(client, parent="missing").json()["detail"]["code"] == "chat_not_found"
    assert create(client, parent="pa_chat_x").status_code == 404
    bg = create(client, parent="internal_bg")
    assert bg.status_code == 409 and bg.json()["detail"]["code"] == "side_chat_parent_invalid"

    side_id = create(client).json()["data"]["chat_id"]
    nested = create(client, parent=side_id)
    assert nested.status_code == 409
    assert nested.json()["detail"]["code"] == "side_chat_parent_invalid"

    user.user_id = "other"
    assert create(client).status_code == 404
    assert client.get("/v1/chats/parent/side-chats").status_code == 404


def test_list_orders_by_last_message_and_reports_running(env):
    client, sessions, _ = env
    older = create(client, quote={"text": "first"}).json()["data"]["chat_id"]
    newer = create(client, quote={"text": "second"}).json()["data"]["chat_id"]
    _add_side_message(sessions, older, "user", "question")
    with sessions() as db:
        db.get(ChatSession, older).last_message_at = utc_now() + timedelta(minutes=5)
        db.add(ChatRun(run_id="side_run", chat_id=newer, user_id="owner", message_id="m_side",
                       status="running"))
        db.commit()
    response = client.get("/v1/chats/parent/side-chats")
    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert [item["chat_id"] for item in items] == [older, newer]
    assert [item["running"] for item in items] == [False, True]
    assert items[0]["message_count"] == 1


def test_side_chats_are_hidden_from_ordinary_listings(env):
    from core.chat.evaluation import pending_evaluations
    from core.chat.references import list_referencable_sessions
    from core.chat.sidebar_status import sidebar_run_statuses
    from core.db.chat_search import search_sessions
    from core.runs.runtime import list_active_runs_for_user

    client, sessions, _ = env
    side_id = create(client, quote={"text": "Violet hidden"}).json()["data"]["chat_id"]
    _add_side_message(sessions, side_id, "user", "Violet question")
    _add_side_message(sessions, side_id, "assistant", "Violet reply")
    with sessions() as db:
        reply = db.query(ChatMessage).filter_by(chat_id=side_id, role="assistant").one()
        now = utc_now()
        db.add(ChatRun(run_id="side_done", chat_id=side_id, user_id="owner",
                       message_id=reply.message_id, status="completed",
                       request_payload={"mode_slug": "standard"},
                       created_at=now - timedelta(minutes=2), completed_at=now, updated_at=now))
        db.add(ChatRun(run_id="side_live", chat_id=side_id, user_id="owner", message_id="m_live",
                       status="running"))
        db.commit()

    listed = client.get("/v1/chats").json()["data"]["items"]
    assert [item["chat_id"] for item in listed] == ["parent"]
    with sessions() as db:
        assert side_id not in {
            row["session"].chat_id
            for row in search_sessions(db, "owner", "Violet", scope="all")[0]
        }
        assert side_id not in {s.chat_id for s in list_referencable_sessions(db, "owner")}
        assert side_id not in {row["chat_id"] for row in sidebar_run_statuses(db, "owner")}
        assert side_id not in pending_evaluations(db, "owner")["chat_ids"]
    live, recent = list_active_runs_for_user("owner", recent_seconds=600)
    assert side_id not in {run.chat_id for run in live} and side_id not in recent


def test_reachable_by_id_and_deletable_without_touching_parent(env):
    client, sessions, _ = env
    side_id = create(client).json()["data"]["chat_id"]
    _add_side_message(sessions, side_id, "user", "side question")
    assert client.get(f"/v1/chats/{side_id}").status_code == 200
    messages = client.get(f"/v1/chats/{side_id}/messages").json()["data"]["items"]
    assert [m["content"] for m in messages] == ["side question"]
    assert client.delete(f"/v1/chats/{side_id}").status_code == 204
    assert client.get("/v1/chats/parent/side-chats").json()["data"]["items"] == []
    with sessions() as db:
        assert db.get(ChatSession, "parent").deleted_at is None
        assert db.query(ChatMessage).filter_by(chat_id="parent").count() == 4


def test_deleting_parent_cascades_to_side_chats(env):
    client, sessions, _ = env
    side_id = create(client).json()["data"]["chat_id"]
    with sessions() as db:
        db.add(ChatSession(chat_id="unrelated", user_id="owner", title="Other"))
        db.commit()
    assert client.delete("/v1/chats/parent").status_code == 204
    with sessions() as db:
        assert db.get(ChatSession, side_id).deleted_at is not None
        assert db.get(ChatSession, "unrelated").deleted_at is None
    assert client.get(f"/v1/chats/{side_id}").status_code == 404


def test_turn_history_has_parent_background_only_up_to_anchor(env):
    from core.chat.operations.session_context import load_session_messages

    client, sessions, _ = env
    side_id = create(client, anchor_message_id="a1").json()["data"]["chat_id"]
    _add_side_message(sessions, side_id, "user", "What does violet mean?")
    with sessions() as db:
        history = load_session_messages(ChatService(db), side_id, "owner")
        assert history[0]["role"] == "user"
        background = history[0]["content"]
        assert background.startswith("以下是主对话截至提问点的上下文")
        assert "Remember violet" in background and "Violet is the answer." in background
        assert "Future secret" not in background
        assert history[-1]["content"] == "What does violet mean?"
        # The parent itself is untouched, and its own history carries no side chat content.
        parent_history = load_session_messages(ChatService(db), "parent", "owner")
        assert "What does violet mean?" not in str(parent_history)
        assert "以下是主对话" not in str(parent_history)
        assert db.query(ChatMessage).filter_by(chat_id="parent").count() == 4


def test_parent_background_is_read_live_and_degrades_on_access_loss(env):
    from core.chat.operations.session_context import load_session_messages

    client, sessions, _ = env
    side_id = create(client, anchor_message_id="a1").json()["data"]["chat_id"]
    _add_side_message(sessions, side_id, "user", "side question")
    with sessions() as db:
        db.get(ChatMessage, "a1").content = "Violet, edited later."
        db.commit()
        history = load_session_messages(ChatService(db), side_id, "owner")
        assert "Violet, edited later." in history[0]["content"]
    with sessions() as db:
        # The parent passes to someone else: its content must stop flowing in.
        db.get(ChatSession, "parent").user_id = "other"
        db.commit()
        history = load_session_messages(ChatService(db), side_id, "owner")
        assert [row["content"] for row in history] == ["side question"]


def test_side_chat_admits_a_run_while_parent_writer_is_running(env):
    from core.chat.sequencer import ChatSequencer

    client, sessions, _ = env
    side_id = create(client).json()["data"]["chat_id"]
    with sessions() as db:
        parent_run = ChatSequencer(db).accept_main_run(
            chat_id="parent", user_id="owner", user_content="long task",
            request_payload={"kind": "stream"},
        )
        assert parent_run.run.writer_slot == "main"
    with sessions() as db:
        side_run = ChatSequencer(db).accept_main_run(
            chat_id=side_id, user_id="owner", user_content="quick side question",
            request_payload={"kind": "stream"},
        )
        assert side_run.run.chat_id == side_id
    with sessions() as db:
        assert db.query(ChatRun).filter(ChatRun.writer_slot == "main").count() == 2
        assert db.query(ChatMessage).filter_by(chat_id="parent", content="quick side question").count() == 0


def test_stream_cannot_mint_a_side_chat_implicitly(env):
    from core.chat.operations.session_context import _ensure_chat_session

    client, sessions, _ = env
    forged = SIDE_CHAT_PREFIX + uuid4().hex
    with sessions() as db:
        with pytest.raises(HTTPException) as raised:
            _ensure_chat_session(ChatService(db), forged, "owner", "hello")
        assert raised.value.status_code == 404
        assert db.get(ChatSession, forged) is None
        # A side chat created through its endpoint is admitted normally.
    side_id = create(client).json()["data"]["chat_id"]
    with sessions() as db:
        assert _ensure_chat_session(ChatService(db), side_id, "owner", "hello").chat_id == side_id


def test_side_chats_cannot_be_forked_or_shared(env, monkeypatch):
    client, sessions, _ = env
    side_id = create(client).json()["data"]["chat_id"]
    _add_side_message(sessions, side_id, "user", "q")
    _add_side_message(sessions, side_id, "assistant", "a")
    forked = client.post(f"/v1/chats/{side_id}/fork", json={"request_id": str(uuid4())})
    assert forked.status_code == 409
    assert forked.json()["detail"]["code"] == "fork_source_invalid"

    from api.routes.v1 import chat_shares
    from core.infra.exceptions import BadRequestError
    import asyncio

    request = chat_shares.CreateChatShareRequest(
        chat_id=side_id, items=[{"role": "user", "content": "q"}]
    )
    with pytest.raises(BadRequestError):
        asyncio.run(chat_shares.create_chat_share(request, user=UserContext(
            user_id="owner", user_center_id="owner", username="Owner")))


def test_parent_checkpoint_replaces_covered_rows_in_background(env):
    from core.chat.operations.session_context import load_session_messages
    from core.db.models import ChatCompactionState
    from core.llm.context import compaction as C

    client, sessions, _ = env
    side_id = create(client, anchor_message_id="a1").json()["data"]["chat_id"]
    with sessions() as db:
        db.add(ChatMessage(
            chat_id="parent", message_id="ckpt", chat_seq=5, role="system", content="summary",
            extra_data={"kind": C.COMPACTION_CHECKPOINT_KIND, "covered_seq": 1,
                        "replacement_history": [{"role": "user", "content": "Summary of turn one"}]},
        ))
        db.flush()
        db.add(ChatCompactionState(chat_id="parent", active_checkpoint_id="ckpt", covered_seq=1,
                                   checkpoint_version=1))
        db.commit()
        background = load_session_messages(ChatService(db), side_id, "owner")[0]["content"]
    assert "Summary of turn one" in background and "Violet is the answer." in background
    assert "Remember violet" not in background and "Future secret" not in background


def test_parent_checkpoint_past_anchor_keeps_only_its_summary(env):
    """A checkpoint covering rows past the anchor must not leak its verbatim tail."""
    from core.chat.operations.session_context import load_session_messages
    from core.db.models import ChatCompactionState
    from core.llm.context import compaction as C

    client, sessions, _ = env
    side_id = create(client, anchor_message_id="a1").json()["data"]["chat_id"]
    with sessions() as db:
        db.add(ChatMessage(
            chat_id="parent", message_id="ckpt", chat_seq=5, role="system", content="summary",
            extra_data={"kind": C.COMPACTION_CHECKPOINT_KIND, "covered_seq": 4,
                        "replacement_history": [
                            {"role": "user", "content": C.SUMMARY_PREFIX + "\nSummary of everything"},
                            {"role": "user", "content": "Future secret question"},
                            {"role": "assistant", "content": "Future secret answer"},
                        ]},
        ))
        db.flush()
        db.add(ChatCompactionState(chat_id="parent", active_checkpoint_id="ckpt", covered_seq=4,
                                   checkpoint_version=1))
        db.commit()
        background = load_session_messages(ChatService(db), side_id, "owner")[0]["content"]
    assert "Summary of everything" in background
    assert "Future secret" not in background


def test_only_parent_owner_can_open_side_chat(env, monkeypatch):
    """A team reader's side chat would be deleted with someone else's parent: refuse it."""
    from core.chat.side_chats import SideChatError, SideChatService

    _, sessions, _ = env
    with sessions() as db:
        parent = db.get(ChatSession, "parent")
        monkeypatch.setattr(ChatService, "get_session_with_access",
                            lambda self, chat_id, user_id: (parent, "read"))
        with pytest.raises(SideChatError) as caught:
            SideChatService(db).create("parent", "other", uuid4(), None, QUOTE)
    assert caught.value.code == "side_chat_parent_invalid"


def test_project_conversation_list_hides_side_chats(env):
    from core.projects.base import BaseProjectService as ProjectService

    client, sessions, _ = env
    side_id = create(client).json()["data"]["chat_id"]
    with sessions() as db:
        for chat_id in ("parent", side_id):
            db.get(ChatSession, chat_id).project_id = None
        db.execute(ChatSession.__table__.update().where(
            ChatSession.chat_id.in_(["parent", side_id])).values(project_id="proj_1"))
        db.commit()
        items, total = ProjectService(db).list_chats("proj_1", "owner")
    ids = [item.get("chat_id") or item.get("id") for item in items]
    assert total == 1 and ids == ["parent"]


def test_compaction_leaves_parent_background_out():
    from core.llm.context.parent_background import PARENT_CONTEXT_HEADER, split_parent_background

    background = {"role": "user", "content": PARENT_CONTEXT_HEADER + "\n\n<main_conversation>x"}
    own = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}]
    assert split_parent_background([background, *own]) == (background, own)
    summary = {"role": "user", "content": "fallback summary"}
    assert split_parent_background([summary, background, *own]) == (background, [summary, *own])
    assert split_parent_background(own) == (None, own)


def test_create_without_quote_from_new_tab(env):
    """The canvas new-tab page opens a side chat on the current chat with no selected passage."""
    client, _, _ = env
    created = client.post("/v1/chats/parent/side-chats", json={"request_id": str(uuid4())})
    assert created.status_code == 201, created.text
    data = created.json()["data"]
    assert data["quote"] is None and data["title"] == "侧边对话"
    assert data["anchor_seq"] == 4, "anchors at the parent's latest settled answer"
    listed = client.get("/v1/chats/parent/side-chats").json()["data"]["items"]
    assert [item["chat_id"] for item in listed] == [data["chat_id"]]
