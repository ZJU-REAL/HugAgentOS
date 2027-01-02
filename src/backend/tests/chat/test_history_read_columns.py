"""Per-turn and per-page reads leave the large JSON columns they do not use in the database."""

from contextlib import contextmanager

import core.chat.compaction.service as compaction
import pytest
from core.agent.constants import CONTEXT_USAGE_SCHEMA_VERSION
from core.chat.compaction.usage_projection import get_chat_context_state
from core.chat.service import ChatService
from core.foundation.db.models import ChatMessage, ChatRun, ChatSession, UserShadow
from core.runs import control
from sqlalchemy import event
from tests.run_support import add_checkpoint


@pytest.fixture
def chat(memory_sessions):
    with memory_sessions() as db:
        db.add(UserShadow(user_id="u", user_center_id="u", username="u"))
        db.add(ChatSession(chat_id="c", user_id="u", title="t"))
        db.commit()
    return memory_sessions


@contextmanager
def _selected(sessions):
    engine, statements = sessions.kw["bind"], []

    def record(_conn, _cursor, statement, *_args):
        if statement.lstrip().startswith("SELECT"):
            statements.append(statement.split("FROM")[0])

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _answer(db, message_id, **columns):
    db.add(
        ChatMessage(message_id=message_id, chat_id="c", role="assistant", content="a", **columns)
    )
    db.commit()


def test_model_history_does_not_load_the_display_cards(chat):
    with chat() as db:
        _answer(
            db, "m", tool_calls=[{"tool_id": "t", "result": "长"}], thinking=[{"content": "想"}]
        )
        with _selected(chat) as statements:
            history = compaction.load_history(ChatService(db), "c", repair=False)
    assert history == [{"role": "assistant", "content": [{"type": "text", "text": "a"}]}]
    messages = [s for s in statements if "chat_messages.model_steps" in s]
    assert messages and not any("tool_calls" in s or "thinking" in s for s in messages)


def test_the_final_write_replaces_stored_json_without_loading_it(chat):
    steps = [{"kind": "assistant", "blocks": [{"type": "text", "text": "终"}]}]
    with chat() as db:
        _answer(
            db, "m", tool_calls=[{"tool_id": "t", "result": "旧"}], thinking=[{"content": "旧"}]
        )
    with chat() as db:
        with _selected(chat) as statements:
            ChatService(db).upsert_message(
                chat_id="c",
                role="assistant",
                content="终\x00稿",
                message_id="m",
                tool_calls=[{"tool_id": "t", "result": "新\x00"}],
                model_steps=steps,
                extra_data={"route": "main"},
                commit=False,
            )
            db.commit()
        assert not any("model_steps" in s or "tool_calls" in s for s in statements)
    with chat() as db:
        row = db.get(ChatMessage, "m")
        assert (row.content, row.model_steps, row.extra_data) == ("终稿", steps, {"route": "main"})
        assert row.tool_calls == [{"tool_id": "t", "result": "新"}] == row.tool_calls_display
        assert row.thinking == [{"content": "旧"}]  # Not given, so left alone.


def test_context_usage_is_the_latest_turns_and_nothing_else_is_read(chat):
    def usage(tokens, schema=CONTEXT_USAGE_SCHEMA_VERSION):
        return {"schema_version": schema, "used": tokens}

    with chat() as db:
        _answer(db, "m1", extra_data={"segments": ["长"], "context_usage": usage(1)})
        _answer(db, "m2", extra_data={"segments": ["长"], "context_usage": usage(2)})
        _answer(db, "m3", extra_data={"context_usage": usage(3, schema="older")})
        _answer(db, "m4", extra_data=None)
        with _selected(chat) as statements:
            state = get_chat_context_state(ChatService(db), "c")
    assert state["context_usage"]["used"] == 2 and state["context_usage"]["chat_seq"] == 2
    # The first read is the usage scan; a chat without a checkpoint is then searched for one.
    assert "AS chat_messages_metadata" not in statements[0]


@pytest.mark.parametrize("legacy_state", [False, True])
def test_the_compaction_notice_is_shown_once(chat, legacy_state):
    from core.foundation.db.models import ChatCompactionState

    with chat() as db:
        service = ChatService(db)
        assert compaction.pop_compaction_notice(service, "c") is False
        _answer(db, "m")
        add_checkpoint(service, "c", summary_text="s", replacement_history=[{"role": "user"}])
        if legacy_state:
            db.query(ChatCompactionState).delete()
            db.commit()
    with chat() as db:
        assert compaction.pop_compaction_notice(ChatService(db), "c")
    with chat() as db:
        assert compaction.pop_compaction_notice(ChatService(db), "c") is False


def test_the_sidebar_poll_reads_the_run_kind_not_the_request(chat):
    with chat() as db:
        for run_id, chat_id, status, payload in (
            ("live", "c", "running", {"message": "长", "kind": None}),
            ("done", "c", "completed", {"message": "长"}),
            ("job", "c", "running", {"message": "长", "kind": "internal_job_agent"}),
            ("bare", "c", "completed", None),
        ):
            db.add(
                ChatRun(
                    run_id=run_id,
                    chat_id=chat_id,
                    user_id="u",
                    message_id=run_id,
                    status=status,
                    request_payload=payload,
                )
            )
        db.commit()
    with _selected(chat) as statements:
        live, recent = control.list_active_runs_for_user("u", 3600)
    assert [(run.run_id, run.chat_id, run.status, run.started_at) for run in live] == [
        ("live", "c", "running", None)
    ]
    assert recent == ["c"]
    assert not any("chat_runs.request_payload AS" in s for s in statements)


def test_a_plan_list_loads_all_steps_in_one_read(chat):
    from core.chat.plans.service import PlanService
    from core.foundation.db.models import Plan, PlanStep

    with chat() as db:
        for n in range(4):
            db.add(Plan(plan_id=f"p{n}", user_id="u", title=f"t{n}", task_input="x"))
            db.flush()
            db.add(PlanStep(step_id=f"s{n}", plan_id=f"p{n}", step_order=1, title=f"step{n}"))
        db.commit()
    with chat() as db, _selected(chat) as statements:
        plans = PlanService(db).list_plans("u")
        assert sorted(plan.steps[0].title for plan in plans) == [f"step{n}" for n in range(4)]
    assert len(statements) == 2


def test_file_references_are_listed_without_their_extracted_text(chat, monkeypatch):
    from core.chat.context import collect_historical_attachments
    from core.foundation.db.models import Artifact

    with chat() as db:
        db.add(
            Artifact(
                artifact_id="ua_1",
                user_id="u",
                chat_id="c",
                type="document",
                title="表",
                filename="表.xlsx",
                storage_key="k",
                size_bytes=1,
                summary="摘要",
                parsed_text="长",
                mime_type="x",
            )
        )
        _answer(db, "m", extra_data={"artifacts": [{"file_id": "ua_1"}]})
    with _selected(chat) as statements:
        (item,) = collect_historical_attachments("c", "u", set())
    assert (item["name"], item["summary"], item["deleted"]) == ("表.xlsx", "摘要", False)
    assert not any("parsed_text" in s for s in statements)
