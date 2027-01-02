"""会话引用在接口层的两条契约。

一是挑选接口按当前用户和项目范围收口；二是**发送时渲染的名片和历史重放时渲染的名片
必须一字不差**——两边分别拼一次，刷新一下模型看到的引用就变了，同一轮对话前后不一致。
"""

from __future__ import annotations

from types import SimpleNamespace

import core.chat.admission.request_context as chat_request_context
import core.chat.context as chat_context
import core.foundation.db.engine as db_engine
from fastapi.testclient import TestClient
import pytest
from core.foundation.db.models import ChatCompactionState, ChatMessage, ChatSession, Project
from sqlalchemy.orm import sessionmaker
from tests.http_support import make_api_app, make_user
from tests.db_support import file_engine


@pytest.fixture()
def db_factory(tmp_path):
    engine = file_engine(tmp_path / 'reference.db', tables=[ChatSession.__table__, ChatMessage.__table__, ChatCompactionState.__table__, Project.__table__])
    return sessionmaker(bind=engine)


def _seed(Session):
    with Session() as db:
        for chat_id, user_id, title, project_id in (
            ("p-old", "u1", "项目内旧会话", "p1"),
            ("p-now", "u1", "当前会话", "p1"),
            ("loose", "u1", "项目外会话", None),
            ("alien", "u2", "别人的会话", "p1"),
        ):
            db.add(
                ChatSession(
                    chat_id=chat_id,
                    user_id=user_id,
                    title=title,
                    project_id=project_id,
                    message_count=1,
                )
            )
        for seq, chat_id, role, content in (
            (1, "p-old", "user", "杭州落户积分怎么算"),
            (2, "p-old", "assistant", "按学历、社保、居住三项累计。"),
            (1, "alien", "user", "机密内容"),
        ):
            db.add(
                ChatMessage(
                    message_id=f"{chat_id}-{seq}",
                    chat_id=chat_id,
                    role=role,
                    chat_seq=seq,
                    content=content,
                )
            )
        db.commit()


def _app(Session, *, user_id="u1"):
    import api.routes.v1.chats as chats

    app = make_api_app(chats.router, user=make_user(user_id))

    def _db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[db_engine.get_db] = _db
    return app


@pytest.mark.parametrize(
    "user_id,query,expected",
    [
        ("u1", "project_id=p1&exclude_chat_id=p-now", ["p-old"]),
        ("u1", "q=落户积分", ["p-old"]),
        ("u1", "q=不存在的词", []),
        ("u3", "", []),
    ],
)
def test_referencable_chats_are_scoped_to_owner_and_project(
    db_factory, monkeypatch, user_id, query, expected
):
    monkeypatch.setattr(chat_context, "resolve_db_user_id", lambda _db, uid: uid)
    _seed(db_factory)
    client = TestClient(_app(db_factory, user_id=user_id))
    items = client.get("/v1/chats/referencable?" + query).json()["data"]["items"]
    assert [i["chat_id"] for i in items] == expected
    # 挑选阶段不下发正文，只有标题级信息
    assert all("overview" not in i for i in items)


def test_send_time_and_replay_render_the_same_reference_block(db_factory):
    """引用名片在发送时落库，重放时按落库的快照渲染——两边必须完全一致。"""
    from core.chat.schemas import ChatRequest
    from core.chat.messages.rendering import build_effective_user_message
    from core.chat.compaction.history import normalize_rows

    _seed(db_factory)

    request = ChatRequest(
        chat_id="p-now",
        message="接着上次那段继续说",
        referenced_chats=[{"chat_id": "p-old"}],
    )

    with db_factory() as db:
        block = chat_request_context.resolve_reference_block(db, request, "u1")
        extra = chat_request_context.build_user_extra_data(request)

    assert "项目内旧会话" in block
    assert "chat_id=p-old" in block
    assert [c["chat_id"] for c in extra["referenced_chats"]] == ["p-old"]

    sent = build_effective_user_message(request.message, None, block)

    replayed = normalize_rows(
        [
            SimpleNamespace(
                role="user",
                extra_data=extra,
                content=request.message,
                tool_calls=None,
            )
        ]
    )

    assert replayed[0]["content"] == sent


def test_unreadable_reference_is_dropped_instead_of_leaking(db_factory):
    from core.chat.schemas import ChatRequest

    _seed(db_factory)

    request = ChatRequest(
        chat_id="p-now",
        message="看看这个",
        referenced_chats=[{"chat_id": "alien"}],
    )

    with db_factory() as db:
        block = chat_request_context.resolve_reference_block(db, request, "u1")
        extra = chat_request_context.build_user_extra_data(request)

    assert block == ""
    assert "referenced_chats" not in extra
