"""Files of earlier turns stay readable: collecting them from history and rendering the prompt block."""

from datetime import datetime

import pytest
from sqlalchemy import event

import core.chat.context as chat_context
from core.foundation.db.models import Artifact, ChatMessage, ChatSession, UserFolder, UserShadow
from core.agent.context.additions.file_context import build_historical_files_context
from tests.db_support import memory_engine, session_factory, share_factory

_USER_FILES = ("user", {"attachments": [{"file_id": "ua_1"}]})


@pytest.fixture
def collect(monkeypatch):
    """Seed chat history and artifacts, then run the per-turn scan for user_1."""
    models = (UserShadow, ChatSession, ChatMessage, UserFolder, Artifact)
    engine = memory_engine(tables=[model.__table__ for model in models])
    sessions = session_factory(engine)
    share_factory(monkeypatch, sessions)

    def run(messages, artifacts, exclude=()):
        with sessions() as db:
            for user_id in ("user_1", "other_user"):
                db.add(UserShadow(user_id=user_id, user_center_id=user_id, username=user_id))
            db.add(ChatSession(chat_id="chat_x", user_id="user_1"))
            for seq, (role, extra) in enumerate(messages, start=1):
                db.add(
                    ChatMessage(
                        message_id=f"m{seq}",
                        chat_id="chat_x",
                        chat_seq=seq,
                        role=role,
                        content="body",
                        extra_data=extra,
                    )
                )
            for file_id, fields in artifacts.items():
                values = {
                    "user_id": "user_1",
                    "chat_id": "chat_x",
                    "summary": f"about {file_id}",
                    "extra_data": {},
                    **fields,
                }
                db.add(
                    Artifact(
                        artifact_id=file_id,
                        type="document",
                        title=file_id,
                        filename=f"{file_id}.txt",
                        size_bytes=1,
                        mime_type="text/plain",
                        storage_key=f"k/{file_id}",
                        **values,
                    )
                )
            db.commit()
        return chat_context.collect_historical_attachments("chat_x", "user_1", set(exclude))

    run.engine = engine
    yield run
    engine.dispose()


def test_history_scan_finds_both_file_lists_without_loading_whole_rows(collect):
    statements = []
    event.listen(
        collect.engine,
        "before_cursor_execute",
        lambda conn, cursor, statement, *args: statements.append(statement),
    )
    result = collect(
        [
            _USER_FILES,
            ("assistant", {"artifacts": [{"file_id": "ai_1"}], "segments": [{"type": "text"}]}),
            ("user", {}),
            ("assistant", {"attachments": [{"file_id": "ua_1"}], "artifacts": None}),
        ],
        # An imported "My Space" file keeps the chat it was made in.
        {"ua_1": {}, "ai_1": {"chat_id": None, "extra_data": {"source": "ai_generated"}}},
    )
    assert [(r["file_id"], r["source"], r["summary"]) for r in result] == [
        ("ua_1", "user_upload", "about ua_1"),
        ("ai_1", "ai_generated", "about ai_1"),
    ]
    scan = next(s for s in statements if s.startswith("SELECT") and "FROM chat_messages" in s)
    assert "model_steps" not in scan and "content" not in scan and "thinking" not in scan


def test_current_turn_files_are_excluded(collect):
    messages = [("user", {"attachments": [{"file_id": "ua_1"}, {"file_id": "ua_2"}]})]
    result = collect(messages, {"ua_1": {}, "ua_2": {}}, exclude={"ua_1"})
    assert [r["file_id"] for r in result] == ["ua_2"]


@pytest.mark.parametrize(
    "artifacts",
    [
        {},
        {"ua_1": {"user_id": "other_user", "summary": "secret"}},
        {"ua_1": {"deleted_at": datetime(2026, 1, 1)}},
    ],
    ids=["missing", "foreign_user", "deleted"],
)
def test_unavailable_files_are_marked_deleted_without_their_summary(collect, artifacts):
    result = collect([_USER_FILES], artifacts)
    assert result[0]["deleted"] is True
    assert not result[0].get("summary")


def test_soft_cap_keeps_the_most_recent_files(collect):
    ids = [f"ua_{i:02d}" for i in range(50)]
    messages = [("user", {"attachments": [{"file_id": file_id}]}) for file_id in ids]
    result = collect(messages, {file_id: {"summary": "x" * 200} for file_id in ids})
    assert 0 < len(result) < 50
    assert result[-1]["file_id"] == "ua_49"


def test_context_block_labels_provenance_and_deleted_files():
    assert build_historical_files_context([]) == ""
    block = build_historical_files_context(
        [
            {"file_id": "ua_1", "name": "user.pdf", "source": "user_upload", "summary": "S1"},
            {"file_id": "ai_1", "name": "ai.docx", "source": "ai_generated", "summary": "S2"},
            {"file_id": "ua_2", "name": "gone.pdf", "deleted": True},
        ]
    )
    for token in ("用户上传", "AI 生成", "user.pdf", "ai.docx", "read_artifact", "ua_1"):
        assert token in block
    assert "已删除" in block or "无法读取" in block
