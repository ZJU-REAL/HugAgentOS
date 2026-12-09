"""Personal homepage questions: switches, isolation, what the model sees, and storage."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from api.middleware.error_handler import setup_error_handlers
from api.routes.v1.home_suggestions import router
from core.auth.backend import get_current_user
from core.chat import home_suggestions as hs
from core.db import engine as db_engine
from core.db.engine import get_db
from core.db.models import ChatMessage, ChatRun, ChatSession, ContentBlock, UserShadow
from core.infra.time import utc_now
from core.models.completions.single_turn import Completion
from fastapi import FastAPI
from fastapi.testclient import TestClient
from orchestration.workers import home_suggestions_scheduler as scheduler
from sqlalchemy.orm import sessionmaker

OLD = {"questions": ["旧问题一？"], "generated_at": "2026-12-01T00:00:00+00:00"}
REPLY = ["对比两种预算编制方法的适用场景", "为季度复盘设计一份检查清单"]


@pytest.fixture
def db(db_session, monkeypatch):
    factory = sessionmaker(bind=db_session.get_bind())
    monkeypatch.setattr(db_engine, "SessionLocal", factory)
    db_session.add_all(
        [UserShadow(user_id=u, username=u, extra_data={"theme": u}) for u in ("ann", "bob")]
    )
    db_session.commit()
    return db_session


@pytest.fixture
def model(monkeypatch):
    """The model call; ``model.reply`` is text, an exception, or a callable."""
    state = SimpleNamespace(reply=json.dumps(REPLY, ensure_ascii=False), prompts=[])

    async def complete(_endpoint, prompt, **_kwargs):
        state.prompts.append(prompt)
        reply = state.reply(prompt) if callable(state.reply) else state.reply
        if isinstance(reply, Exception):
            raise reply
        return Completion(text=reply, usage={})

    monkeypatch.setattr(hs, "complete", complete)
    monkeypatch.setattr(hs, "_resolve_followup_endpoint", lambda: object())
    return state


def admin(db, **homepage):
    db.merge(ContentBlock(id="page_config", payload={"homepage": homepage}))
    db.commit()


def store(db, user_id, value):
    user = db.get(UserShadow, user_id)
    user.extra_data = {**user.extra_data, hs.METADATA_KEY: value}
    db.commit()


def metadata(db, user_id):
    db.expire_all()
    return db.get(UserShadow, user_id).extra_data


def chat(db, chat_id, text, user_id="ann", days_ago=0, message_extra=None, **fields):
    active = utc_now() - timedelta(days=days_ago)
    db.add(
        ChatSession(
            chat_id=chat_id, user_id=user_id, title=f"标题 {text[:20]}", last_message_at=active, **fields
        )
    )
    db.flush()
    db.add_all(
        [
            ChatMessage(message_id=f"{chat_id}_u", chat_id=chat_id, chat_seq=1, role="user",
                        content=text, extra_data=message_extra or {}),
            ChatMessage(message_id=f"{chat_id}_a", chat_id=chat_id, chat_seq=2, role="assistant",
                        content="助手的回答", extra_data={}),
        ]
    )
    db.commit()


def client(db, user_id="ann"):
    app = FastAPI()
    setup_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    if user_id:
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id=user_id)
    return TestClient(app)


# ── endpoints ──────────────────────────────────────────────────────────


def test_admin_switch_defaults_to_off_and_hides_questions(db):
    store(db, "ann", OLD)
    for homepage in ({}, {"ai_suggestions": False}):
        admin(db, **homepage)
        assert client(db).get("/v1/home-suggestions").json()["data"] == {
            "ai_enabled": False, "questions": [], "generated_at": None,
        }
    admin(db, ai_suggestions=True)
    assert client(db).get("/v1/home-suggestions").json()["data"] == {
        "ai_enabled": True, **OLD,
    }


def test_a_user_only_sees_their_own(db):
    admin(db, ai_suggestions=True)
    store(db, "ann", OLD)
    assert client(db, "ann").get("/v1/home-suggestions").json()["data"]["questions"] == ["旧问题一？"]
    assert client(db, "bob").get("/v1/home-suggestions").json()["data"]["questions"] == []


def test_login_is_required(db, monkeypatch):
    monkeypatch.setattr("core.auth.backend._auth_mode", lambda: "session")
    assert client(db, user_id=None).get("/v1/home-suggestions").status_code == 401


# ── what the model sees ────────────────────────────────────────────────


def test_only_the_users_own_ordinary_messages_are_read(db):
    chat(db, "mine", "预算怎么编")
    chat(db, "theirs", "别人的会话", user_id="bob")
    chat(db, "deleted", "已删除", deleted_at=utc_now())
    chat(db, "archived", "已归档", archived=True)
    chat(db, "pa_chat_1", "个人智能体")
    chat(db, "side_1", "侧边对话")
    chat(db, "auto", "定时任务", extra_data={"automation_run": True})
    chat(db, "agent_api", "外部调用者", extra_data={"agent_api_scope": {"public_chat_visitor": "x"}})
    chat(db, "project_api", "外部调用者", extra_data={"project_api_scope": {}})
    chat(db, "channel", "群成员说的话", channel_id="c1")
    chat(db, "wake", "系统指令", message_extra={"hidden_in_chat": True})
    chat(db, "fork", "从旧会话复制", message_extra={"forked_history": True})
    chat(db, "shared", "团队会话")
    db.add_all(
        [
            ChatRun(run_id="r1", chat_id="mine", user_id="ann", message_id="m1", status="completed"),
            ChatRun(run_id="r2", chat_id="shared", user_id="bob", message_id="m2", status="completed"),
        ]
    )
    db.commit()
    assert hs.recent_conversations(db, "ann") == [{"title": "标题 预算怎么编", "messages": ["预算怎么编"]}]


def test_input_is_bounded_and_newest_first(db):
    for index in range(12):
        chat(db, f"c{index:02}", f"{index:02}" + "长" * 500, days_ago=index)
    found = hs.recent_conversations(db, "ann")
    assert [item["messages"][0][:2] for item in found] == [f"{i:02}" for i in range(10)]
    assert all(len(item["messages"][0]) == hs.MESSAGE_MAX_CHARS for item in found)


def test_only_recently_active_users_are_processed(db):
    db.add_all([UserShadow(user_id=u, username=u) for u in ("idle", "bot")])
    db.commit()
    chat(db, "a", "你好", days_ago=2)
    chat(db, "b", "你好", user_id="bob", days_ago=1)
    chat(db, "i", "你好", user_id="idle", days_ago=8)
    chat(db, "t", "你好", user_id="bot", extra_data={"automation_run": True})
    assert hs.active_user_ids(db, 10) == ["bob", "ann"]
    assert hs.active_user_ids(db, 1) == ["bob"]


# ── parsing ────────────────────────────────────────────────────────────


def test_parse_keeps_up_to_nine_clean_questions():
    many = [f"问题内容编号 {i}" for i in range(12)]
    assert hs.parse_questions(f"好的：\n```json\n{json.dumps(many)}\n```") == many[:9]
    assert hs.parse_questions('["第一个\\n问题", "第一个 问题", "短", 3, null]') == ["第一个 问题"]
    for raw in ("", "没有建议", "[不是 JSON]", '{"a": 1}'):
        assert hs.parse_questions(raw) == []


@pytest.mark.parametrize(
    "question",
    ["联系 13800138000 确认方案", "拨打 138-0013-8000 回访", "给 li@example.com 写邮件",
     "分析 300万元 采购是否合理", "How to spend $500 wisely"],
)
def test_questions_with_contact_details_or_amounts_are_dropped(question):
    ok = "复盘 2026-12-04 发布的产业政策"
    assert hs.parse_questions(json.dumps([question, ok])) == [ok]


# ── generation and storage ─────────────────────────────────────────────


def test_generation_stores_questions_next_to_other_settings(db, model):
    chat(db, "mine", "预算怎么编")
    assert asyncio.run(hs.generate_for_user("ann")) == REPLY
    saved = metadata(db, "ann")
    assert saved["theme"] == "ann"
    assert saved[hs.METADATA_KEY]["questions"] == REPLY
    assert saved[hs.METADATA_KEY]["generated_at"]
    assert "预算怎么编" in model.prompts[0] and "助手的回答" not in model.prompts[0]


@pytest.mark.parametrize("reply", ["[]", "抱歉，无法生成"])
def test_an_unusable_reply_keeps_the_previous_questions(db, model, reply):
    chat(db, "mine", "预算怎么编")
    store(db, "ann", OLD)
    model.reply = reply
    assert asyncio.run(hs.generate_for_user("ann")) == []
    assert metadata(db, "ann")[hs.METADATA_KEY] == OLD


def test_settings_changed_during_the_model_call_are_kept(db, model):
    chat(db, "mine", "预算怎么编")

    def change_theme(_prompt):
        with db_engine.SessionLocal() as other:
            user = other.get(UserShadow, "ann")
            user.extra_data = {**user.extra_data, "theme": "dark"}
            other.commit()
        return json.dumps(REPLY)

    model.reply = change_theme
    asyncio.run(hs.generate_for_user("ann"))
    saved = metadata(db, "ann")
    assert saved["theme"] == "dark" and saved[hs.METADATA_KEY]["questions"] == REPLY


# ── nightly job ────────────────────────────────────────────────────────


@pytest.fixture
def day_lock(monkeypatch):
    async def acquire(*_args, **_kwargs):
        return True

    monkeypatch.setattr(scheduler, "acquire_day_lock", acquire)


def test_one_failing_user_does_not_stop_the_others(db, model, day_lock):
    admin(db, ai_suggestions=True)
    chat(db, "a", "安的问题")
    chat(db, "b", "博的问题", user_id="bob")
    store(db, "ann", OLD)
    model.reply = lambda prompt: (
        RuntimeError("model down") if "安的问题" in prompt else json.dumps(REPLY)
    )
    asyncio.run(scheduler.HomeSuggestionsScheduler()._fire_once())
    assert metadata(db, "ann")[hs.METADATA_KEY] == OLD
    assert metadata(db, "bob")[hs.METADATA_KEY]["questions"] == REPLY


@pytest.mark.parametrize(
    "homepage",
    [{}, {"ai_suggestions": False}, {"ai_suggestions": True, "show_suggestions": False}],
)
def test_the_job_does_nothing_while_an_admin_switch_is_off(db, model, day_lock, homepage):
    admin(db, **homepage)
    chat(db, "a", "你好")
    asyncio.run(scheduler.HomeSuggestionsScheduler()._fire_once())
    assert model.prompts == []
