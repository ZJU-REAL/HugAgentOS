"""Fixtures and route helpers shared by the API tests."""
import pytest
from sqlalchemy.orm import sessionmaker

import core.auth.users as chat_services_UserService_module
import core.chat.context as chat_context
import core.chat.operations.agent_targets as chat_agent_targets
import core.chat.operations.request_context as chat_request_context
import core.chat.operations.session_context as chat_session_context
from core.auth.backend import UserContext
from core.db.models import ChatMessage, ChatRun, ChatSession, TaskNumberCounter, UserShadow
from tests.db_support import file_engine


@pytest.fixture
def alice(db_session):
    u = UserShadow(user_id="user_alice", username="Alice", email="alice@example.com")
    db_session.add(u)
    db_session.commit()
    return u


@pytest.fixture
def bob(db_session):
    u = UserShadow(user_id="user_bob", username="Bob", email="bob@example.com")
    db_session.add(u)
    db_session.commit()
    return u


def route_database(tmp_path, name: str = "route.db"):
    engine = file_engine(
        tmp_path / name,
        tables=[
            ChatSession.__table__,
            ChatMessage.__table__,
            ChatRun.__table__,
            TaskNumberCounter.__table__,
        ],
        timeout=60,
    )
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(ChatSession(chat_id="chat-1", user_id="user-1", title="test"))
        db.commit()
    return engine, Session


def route_user() -> UserContext:
    return UserContext(user_id="user-1", user_center_id="center-1", username="test")


def patch_common_chat_route(monkeypatch) -> None:
    class FakeUserService:
        def __init__(self, _db):
            pass

        def get_user_settings(self, _user_id):
            return {}

    monkeypatch.setattr(chat_services_UserService_module, "UserService", FakeUserService)
    monkeypatch.setattr(chat_session_context, "ensure_main_model_configured", lambda: None)
    monkeypatch.setattr(
        chat_agent_targets,
        "_resolve_chat_agent_targets",
        lambda _db, request, _user_id: (request, None, request.message, None),
    )
    monkeypatch.setattr(chat_session_context, "resolve_selected_model_provider_id", lambda *_args: None)
    monkeypatch.setattr(
        chat_session_context,
        "resolve_actual_chat_model_name",
        lambda request, _: request.model_name,
    )
    monkeypatch.setattr(chat_context, "resolve_enabled_capabilities", lambda *_args: (None, None, None))
    monkeypatch.setattr(chat_session_context, "_ensure_chat_session", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(chat_request_context, "build_ctx", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(chat_request_context, "_build_user_extra_data", lambda *_args: {})
