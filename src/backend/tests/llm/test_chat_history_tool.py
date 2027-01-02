"""智能体读取历史会话的两个工具（list_related_chats / read_chat）。"""

import pytest
from core.agent.tools.reading.chat_history_tool import register_chat_history_tools
from core.foundation.db.models import ChatMessage, ChatSession
from tests.db_support import file_engine, session_factory, share_factory
from tests.llm.conftest import FakeToolkit, tool_payload

_PAST = ["杭州落户积分怎么算", "按学历、社保、居住三项累计。", "社保断缴怎么办"]


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """u1 在 p1 项目的会话 now 里：同项目有自己的 past 和别人的 alien。返回按名字调用的函数。"""
    factory = session_factory(file_engine(tmp_path / "tool.db"))
    with factory() as db:
        for chat, user, title, texts in (
            ("past", "u1", "落户积分", _PAST),
            ("now", "u1", "当前", []),
            ("alien", "u2", "别人的", ["机密内容"]),
        ):
            db.add(
                ChatSession(
                    chat_id=chat,
                    user_id=user,
                    title=title,
                    project_id="p1",
                    message_count=len(texts),
                )
            )
            for seq, content in enumerate(texts, start=1):
                message = {"message_id": f"{chat}-{seq}", "chat_id": chat, "chat_seq": seq}
                role = "user" if seq % 2 else "assistant"
                db.add(ChatMessage(**message, role=role, content=content))
        db.commit()
    share_factory(monkeypatch, factory)
    toolkit = FakeToolkit()
    register_chat_history_tools(toolkit, user_id="u1", chat_id="now", project_id="p1")
    assert set(toolkit.tools) == {"list_related_chats", "read_chat"}

    async def call(name, **args):
        return tool_payload(await toolkit.tools[name](**args))

    return call


def test_registration_is_skipped_without_a_user():
    toolkit = FakeToolkit()
    register_chat_history_tools(toolkit, user_id="")
    assert toolkit.tools == {}


async def test_listing_stays_in_project_and_excludes_the_running_chat(tools):
    data = await tools("list_related_chats")
    assert data["ok"] is True and data["scope"] == "project"
    assert [c["chat_id"] for c in data["chats"]] == ["past"]
    assert "overview" not in data["chats"][0]
    for query, found in (("社保断缴", ["past"]), ("毫不相干", [])):
        hits = await tools("list_related_chats", query=query)
        assert [c["chat_id"] for c in hits["chats"]] == found


async def test_read_returns_paged_messages_or_the_overview_card(tools):
    first = await tools("read_chat", chat_id="past", limit=2)
    assert first["ok"] is True and first["mode"] == "full" and first["title"] == "落户积分"
    rest = await tools("read_chat", chat_id="past", offset=first["next_offset"])
    assert (first["has_more"], rest["has_more"]) == (True, False)
    pages = [[m["content"] for m in page["messages"]] for page in (first, rest)]
    assert pages == [_PAST[:2], _PAST[2:]]
    card = await tools("read_chat", chat_id="past", mode="card")
    assert card["mode"] == "card" and _PAST[0] in card["overview"]


async def test_another_users_chat_is_refused_even_with_a_valid_id(tools):
    denied = await tools("read_chat", chat_id="alien")
    assert denied["ok"] is False and "无权访问" in denied["error"]
    assert "机密内容" not in str(denied)


async def test_bad_arguments_are_rejected_with_a_usable_message(tools):
    assert (await tools("read_chat", chat_id="  "))["ok"] is False
    bad_mode = await tools("read_chat", chat_id="past", mode="whatever")
    assert bad_mode["ok"] is False and "full / digest / card" in bad_mode["error"]


async def test_digest_is_generated_once_then_served_from_cache(tools, monkeypatch):
    summaries = [None, "这段会话讨论了落户积分。"]

    async def summarize(_history, *, timeout):
        return summaries.pop(0)

    monkeypatch.setattr("core.chat.compaction.summary.summarize", summarize)
    failed, first, second = [
        await tools("read_chat", chat_id="past", mode="digest") for _ in range(3)
    ]
    assert failed["digest"] == "" and "mode='full'" in failed["note"]
    assert first["digest"] == second["digest"] == "这段会话讨论了落户积分。"
    assert (first["cached"], second["cached"]) == (False, True)
