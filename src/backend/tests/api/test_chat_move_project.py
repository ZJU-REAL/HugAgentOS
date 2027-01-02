"""Moving a chat to another project: saved, messages kept, and the next turn runs in the new project."""

from __future__ import annotations

import core.foundation.db.engine as db_engine
import core.runs.control as run_runtime
import pytest
from core.chat.admission.start import _check_project
from core.chat.compaction.history import normalize_rows
from core.chat.messages import project_move
from core.chat.schemas import ChatRequest
from core.chat.service import ChatService
from core.foundation.db.models import ChatMessage, ChatRun, ChatSession, Team, TeamMember
from core.workspace.projects.edition import ProjectService, build_project_ctx_from_chat_id
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from tests.http_support import make_api_app, make_user


@pytest.fixture
def client(db_session, monkeypatch):
    import api.routes.v1.chats as chats

    monkeypatch.setattr(
        run_runtime.engine, "SessionLocal", sessionmaker(bind=db_session.get_bind())
    )

    def _client(user):
        app = make_api_app(chats.router, user=make_user(user.user_id))
        app.dependency_overrides[db_engine.get_db] = lambda: db_session
        return TestClient(app, raise_server_exceptions=False)

    return _client


@pytest.fixture
def projects(db_session, alice):
    svc = ProjectService(db_session)
    return [
        svc.create_personal(alice.user_id, name=name).project_id for name in ("旧项目", "新项目")
    ]


@pytest.fixture
def chat(db_session, alice, projects):
    row = ChatSession(
        chat_id="c1", user_id=alice.user_id, title="X", project_id=projects[0], message_count=1
    )
    side = ChatSession(
        chat_id="side_c1",
        user_id=alice.user_id,
        title="S",
        project_id=projects[0],
        parent_chat_id="c1",
    )
    db_session.add(row)
    db_session.commit()
    db_session.add_all(
        [
            side,
            ChatMessage(message_id="m1", chat_id="c1", role="user", content="之前说的", chat_seq=1),
        ]
    )
    db_session.commit()
    return row


def _project_of(db, chat_id):
    db.expire_all()
    return db.get(ChatSession, chat_id).project_id


def test_moved_chat_keeps_messages_and_next_turn_uses_the_new_project(
    client, db_session, alice, chat, projects
):
    old, new = projects
    response = client(alice).patch("/v1/chats/c1", json={"project_id": new})
    assert response.status_code == 200
    assert response.json()["data"]["project_id"] == new
    assert _project_of(db_session, "side_c1") == new
    messages = db_session.query(ChatMessage).filter(ChatMessage.chat_id == "c1").all()
    assert [m.content for m in messages] == ["之前说的"]
    # A page that still shows the old project cannot pull the turn back into it.
    request = ChatRequest(chat_id="c1", message="继续", project_id=old)
    _check_project(db_session, request, alice.user_id)
    assert request.project_id == new
    assert build_project_ctx_from_chat_id(db_session, "c1")["project_name"] == "新项目"


def test_null_takes_the_chat_out_and_other_updates_leave_the_project(
    client, db_session, alice, chat, projects
):
    api = client(alice)
    assert api.patch("/v1/chats/c1", json={"title": "改名"}).status_code == 200
    assert _project_of(db_session, "c1") == projects[0]
    assert api.patch("/v1/chats/c1", json={"project_id": None}).status_code == 200
    assert _project_of(db_session, "c1") is None


def test_cannot_move_to_an_invisible_project_or_while_answering(
    client, db_session, alice, bob, chat, projects
):
    foreign = ProjectService(db_session).create_personal(bob.user_id, name="B").project_id
    api = client(alice)
    assert api.patch("/v1/chats/c1", json={"project_id": foreign}).status_code == 404
    db_session.add(
        ChatRun(
            run_id="r1",
            chat_id="c1",
            user_id=alice.user_id,
            message_id="a1",
            status="running",
            request_payload={},
        )
    )
    db_session.commit()
    assert api.patch("/v1/chats/c1", json={"project_id": projects[1]}).status_code == 409
    assert _project_of(db_session, "c1") == projects[0]


def test_sharing_does_not_follow_the_chat_and_only_its_owner_moves_it(
    client, db_session, alice, bob, chat, projects
):
    db_session.add(Team(team_id="t1", name="T", owner_user_id=alice.user_id, source="manual"))
    for user, role in ((alice, "owner"), (bob, "member")):
        db_session.add(
            TeamMember(team_id="t1", user_id=user.user_id, role=role, file_permission="editor")
        )
    db_session.commit()
    svc = ProjectService(db_session)
    first, second = (
        svc.create_team(alice.user_id, "t1", name=name, description=None).project_id
        for name in ("T1", "T2")
    )
    chat.project_id, chat.share_scope = first, "team_edit"
    db_session.commit()
    assert client(bob).patch("/v1/chats/c1", json={"project_id": second}).status_code == 403
    response = client(alice).patch("/v1/chats/c1", json={"project_id": second})
    assert response.json()["data"]["share_scope"] == "private"
    db_session.expire_all()
    assert ChatService(db_session).get_session_with_access("c1", bob.user_id) is None


def test_the_model_is_told_once_and_every_replay_shows_the_same_notice(
    client, db_session, alice, chat, projects
):
    api = client(alice)
    assert api.patch("/v1/chats/c1", json={"project_id": projects[1]}).status_code == 200
    db_session.expire_all()
    for chat_id in ("c1", "side_c1"):
        assert project_move.pending(db_session.get(ChatSession, chat_id), "继续") == {
            "name": "新项目"
        }
    row = db_session.get(ChatSession, "c1")
    assert project_move.pending(row, "/compact") is None

    move = project_move.pending(row, "继续")
    sent = project_move.with_notice("继续", move)
    assert "已移动到项目「新项目」下" in sent and sent.endswith("继续")
    db_session.add(
        ChatMessage(
            message_id="m2",
            chat_id="c1",
            role="user",
            content="继续",
            chat_seq=2,
            extra_data={"project_move": move},
        )
    )
    project_move.told(db_session, "c1")
    db_session.commit()
    db_session.expire_all()
    assert project_move.pending(db_session.get(ChatSession, "c1"), "再继续") is None
    rows = (
        db_session.query(ChatMessage).filter_by(chat_id="c1").order_by(ChatMessage.chat_seq).all()
    )
    assert [row["content"] for row in normalize_rows(rows)] == ["之前说的", sent]

    api.patch("/v1/chats/c1", json={"project_id": None})
    db_session.expire_all()
    left = project_move.pending(db_session.get(ChatSession, "c1"), "继续")
    assert "不属于任何项目" in project_move.with_notice("继续", left)


def test_an_empty_chat_has_nothing_to_correct(client, db_session, alice, chat, projects):
    chat.message_count = 0
    db_session.commit()
    client(alice).patch("/v1/chats/c1", json={"project_id": projects[1]})
    db_session.expire_all()
    assert project_move.pending(db_session.get(ChatSession, "c1"), "你好") is None
