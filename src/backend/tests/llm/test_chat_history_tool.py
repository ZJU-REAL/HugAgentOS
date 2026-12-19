"""智能体读取历史会话的两个工具（list_related_chats / read_chat）。"""
from __future__ import annotations

import json

import pytest
from core.db.models import ChatMessage, ChatSession
from core.llm.tools.chat_history_tool import register_chat_history_tools
from sqlalchemy.orm import sessionmaker
from tests.db_support import file_engine, share_factory
from tests.llm.conftest import FakeToolkit, tool_payload


@pytest.fixture
def wired(tmp_path, monkeypatch):
    Session = sessionmaker(bind=file_engine(tmp_path / "tool.db"))
    with Session() as db:
        db.add_all(
            [
                ChatSession(chat_id="past", user_id="u1", title="落户积分", project_id="p1", message_count=3),
                ChatSession(chat_id="now", user_id="u1", title="当前", project_id="p1", message_count=0),
                ChatSession(chat_id="alien", user_id="u2", title="别人的", project_id="p1", message_count=1),
            ]
        )
        db.add_all(
            [
                ChatMessage(message_id="a1", chat_id="past", role="user", chat_seq=1, content="杭州落户积分怎么算"),
                ChatMessage(message_id="a2", chat_id="past", role="assistant", chat_seq=2, content="按学历、社保、居住三项累计。"),
                ChatMessage(message_id="a3", chat_id="past", role="user", chat_seq=3, content="社保断缴怎么办"),
                ChatMessage(message_id="b1", chat_id="alien", role="user", chat_seq=1, content="机密内容"),
            ]
        )
        db.commit()
    share_factory(monkeypatch, Session)
    toolkit = FakeToolkit()
    register_chat_history_tools(toolkit, user_id="u1", chat_id="now", project_id="p1")
    return toolkit


def test_both_tools_are_registered(wired):
    assert set(wired.tools) == {"list_related_chats", "read_chat"}


def test_registration_is_skipped_without_a_user():
    toolkit = FakeToolkit()
    register_chat_history_tools(toolkit, user_id="")
    assert toolkit.tools == {}


@pytest.mark.asyncio
async def test_listing_stays_in_project_and_excludes_the_running_chat(wired):
    data = tool_payload(await wired.tools["list_related_chats"]())
    assert data["ok"] is True and data["scope"] == "project"
    assert [c["chat_id"] for c in data["chats"]] == ["past"]
    assert "overview" not in data["chats"][0]


@pytest.mark.asyncio
async def test_listing_accepts_a_keyword(wired):
    hit = tool_payload(await wired.tools["list_related_chats"](query="社保断缴"))
    miss = tool_payload(await wired.tools["list_related_chats"](query="毫不相干"))
    assert [c["chat_id"] for c in hit["chats"]] == ["past"] and miss["chats"] == []


@pytest.mark.asyncio
async def test_read_returns_paged_messages(wired):
    first = tool_payload(await wired.tools["read_chat"](chat_id="past", limit=2))
    assert first["ok"] is True and first["mode"] == "full" and first["title"] == "落户积分"
    assert [m["content"] for m in first["messages"]] == ["杭州落户积分怎么算", "按学历、社保、居住三项累计。"]
    assert first["has_more"] is True

    rest = tool_payload(await wired.tools["read_chat"](chat_id="past", offset=first["next_offset"]))
    assert [m["content"] for m in rest["messages"]] == ["社保断缴怎么办"] and rest["has_more"] is False


@pytest.mark.asyncio
async def test_read_card_mode_gives_the_overview(wired):
    card = tool_payload(await wired.tools["read_chat"](chat_id="past", mode="card"))
    assert card["mode"] == "card" and "杭州落户积分怎么算" in card["overview"]


@pytest.mark.asyncio
async def test_another_users_chat_is_refused_even_with_a_valid_id(wired):
    denied = tool_payload(await wired.tools["read_chat"](chat_id="alien"))
    assert denied["ok"] is False and "无权访问" in denied["error"]
    assert "机密内容" not in json.dumps(denied, ensure_ascii=False)


@pytest.mark.asyncio
async def test_bad_arguments_are_rejected_with_a_usable_message(wired):
    empty = tool_payload(await wired.tools["read_chat"](chat_id="  "))
    bad_mode = tool_payload(await wired.tools["read_chat"](chat_id="past", mode="whatever"))
    assert empty["ok"] is False and bad_mode["ok"] is False and "full / digest / card" in bad_mode["error"]


@pytest.mark.asyncio
async def test_digest_is_generated_once_then_served_from_cache(wired, monkeypatch):
    calls = {"n": 0}

    async def fake_summarize(_history, *, timeout):
        calls["n"] += 1
        return "这段会话讨论了杭州落户积分的构成与社保断缴的处理。"

    monkeypatch.setattr("core.chat.compaction.summary._summarize", fake_summarize)
    first = tool_payload(await wired.tools["read_chat"](chat_id="past", mode="digest"))
    second = tool_payload(await wired.tools["read_chat"](chat_id="past", mode="digest"))
    assert first["digest"].startswith("这段会话讨论了") and first["cached"] is False
    assert second["cached"] is True and calls["n"] == 1


@pytest.mark.asyncio
async def test_digest_failure_points_at_the_full_text_path(wired, monkeypatch):
    async def failing_summarize(_history, *, timeout):
        return None

    monkeypatch.setattr("core.chat.compaction.summary._summarize", failing_summarize)
    result = tool_payload(await wired.tools["read_chat"](chat_id="past", mode="digest"))
    assert result["digest"] == "" and "mode='full'" in result["note"]
