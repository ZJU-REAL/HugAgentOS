"""Open Personal Agent pages hear about committed changes through the run event log, not by polling."""

import asyncio
import json
import time
import uuid

import pytest

from core.foundation.db.models import ChatMessage, ChatSession
from personal_agent.computer import devices
from personal_agent.conversation import live
from personal_agent.models import PersonalAgent, PersonalDevice, PersonalWorkItem
from tests.db_support import memory_engine, patch_session_local, session_factory
from personal_agent.constants import COMPUTER_TOPIC


@pytest.fixture
def factory(monkeypatch):
    engine = memory_engine()
    # The publisher looks owners up with its own sessions.
    made = patch_session_local(monkeypatch, session_factory(engine), devices)
    monkeypatch.setattr(live, "redis_configured", lambda: False)
    yield made
    engine.dispose()


@pytest.fixture
def heard(monkeypatch):
    """(person, topic) pairs handed to the publisher, instead of publishing them."""
    got = []

    class Recorder:
        def submit(self, refs):
            got.append(set(refs))

    monkeypatch.setattr(live, "_publisher", lambda: Recorder())
    return got


def owner_with_agent(db, user):
    chat = "pa_chat_" + user
    db.add(ChatSession(chat_id=chat, user_id=user, title="home"))
    db.add(PersonalAgent(id="pa_" + user, user_id=user, chat_id=chat, sandbox_session_id="sb_" + user))
    db.commit()
    return chat


def message(chat, seq, **extra):
    return ChatMessage(message_id=f"{chat}_{seq}", chat_id=chat, chat_seq=seq, role="assistant", content="", extra_data=extra)


def computer(ident, user, last_seen):
    return PersonalDevice(id=ident, user_id=user, name="Mac", platform="macos", secret_hash="x", capabilities=[], last_seen=last_seen)


def test_other_chats_and_rolled_back_writes_are_not(factory, heard):
    with factory() as db:
        db.add(ChatSession(chat_id="chat_plain", user_id="u2", title="plain"))
        db.add(ChatMessage(message_id="m1", chat_id="chat_plain", chat_seq=1, role="user", content="hi"))
        db.commit()
        chat = owner_with_agent(db, "u3")
        heard.clear()
        db.add(message(chat, 1))
        db.flush()
        db.rollback()
    assert heard == []


def test_streaming_text_is_quiet_until_the_reply_is_complete(factory, heard):
    with factory() as db:
        chat = owner_with_agent(db, "u4")
        row = message(chat, 1, streaming=True)
        db.add(row)
        db.commit()
        heard.clear()
        row.content = "partial"
        row.extra_data = {"streaming": True, "activity": "web_search"}
        db.commit()
        assert heard == []
        row.content = "done"
        row.extra_data = {"streaming": False}
        db.commit()
    assert heard == [{("u4", chat)}]


def test_a_heartbeat_is_announced_only_when_the_computer_comes_online(factory, heard):
    with factory() as db:
        device = computer("pa_device_1", "u6", time.time())
        db.add(device)
        db.commit()
        heard.clear()
        device.last_seen = time.time()
        db.commit()
        assert heard == []
        device.last_seen = time.time() - 3600
        db.commit()
        heard.clear()
        device.last_seen = time.time()
        db.commit()
    assert heard == [{("u6", None)}]


def test_a_commit_reaches_the_owners_open_page(factory):
    user = "u_" + uuid.uuid4().hex[:8]
    with factory() as db:
        chat = owner_with_agent(db, user)

    async def scenario():
        frames = live.follow(user)
        assert json.loads((await anext(frames))[6:]) == {"type": "ready"}
        pending = asyncio.ensure_future(anext(frames))
        await asyncio.sleep(0.05)
        with factory() as db:
            db.add(message(chat, 1))
            db.add(PersonalWorkItem(id="pa_task_" + user, agent_id="pa_" + user, goal="g", status="queued", request_key="k"))
            db.commit()
        frame = await asyncio.wait_for(pending, 5)
        await frames.aclose()
        return frame

    frame = asyncio.run(scenario())
    # The message and the task, committed together, arrive as one signal naming the conversation,
    # with ``state`` for the task, which has no topic of its own.
    assert json.loads(frame[6:]) == {"type": "changed", "topics": [chat, "state"]}


def test_bulk_statements_are_announced_to_the_rows_owners(factory, heard):
    from sqlalchemy import update
    from personal_agent.models import PersonalSessionOperation
    with factory() as db:
        chat = owner_with_agent(db, "u11")
        db.add(PersonalWorkItem(id="pa_task_u11", agent_id="pa_u11", goal="g", status="running", request_key="k"))
        db.add(PersonalSessionOperation(id="op1", user_id="u11", target="device:d", request_key="r", operation="chat.list", args={}, deadline=time.time() + 60))
        db.add(message(chat, 1))
        db.commit()
        heard.clear()
        db.execute(update(PersonalWorkItem).where(PersonalWorkItem.id == "pa_task_u11").values(status="completed"))
        db.execute(update(PersonalSessionOperation).where(PersonalSessionOperation.user_id == "u11").values(status="completed"))
        db.execute(update(ChatMessage).where(ChatMessage.chat_id == chat).values(content="x"))
        db.commit()
    assert heard == [{("u11", None), ("u11", "operation:op1"), ("u11", chat)}]


def test_a_heartbeat_with_chat_changes_tells_the_owners_pages(factory, heard):
    with factory() as db:
        paired = devices.pair(db, "u12", "Mac", "macos", ["hugagent.sessions"])
        device = db.get(PersonalDevice, paired["id"])
        device.sessions_enabled = 1
        db.commit()
        heard.clear()
        devices.heartbeat(db, paired["id"], paired["token"], False, True, changed_chats=["c1"], chat_list_changed=True)
        topic = "device:" + paired["id"]
        assert {("u12", topic), ("u12", topic + ":c1")} <= set().union(*heard)
        # Without session consent the computer's chats are not announced.
        heard.clear()
        devices.heartbeat(db, paired["id"], paired["token"], False, False, changed_chats=["c2"])
    assert not any(topic and topic.endswith(":c2") for pairs in heard for _user, topic in pairs)


def test_a_changed_cloud_screen_is_announced_and_its_thumbnail_kept(monkeypatch):
    import base64, io
    from PIL import Image
    from personal_agent.computer import human_control

    stored, told = {}, []

    class State:
        async def put(self, key, value, ttl=None): stored[key] = value
        async def drop(self, *keys): [stored.pop(key, None) for key in keys]

    monkeypatch.setattr(human_control, "get_ephemeral_state", lambda: State())
    monkeypatch.setattr(live, "announce", lambda users, topics: told.append((set(users), list(topics))))
    image = io.BytesIO()
    Image.new("RGB", (800, 500), "white").save(image, format="PNG")
    asyncio.run(human_control.screen_changed("pa_u21", "u21", base64.b64encode(image.getvalue()).decode()))
    assert json.loads(stored["pa:preview:pa_u21"])["image"].startswith("data:image/jpeg;base64,")
    asyncio.run(human_control.screen_changed("pa_u21", "u21"))
    assert "pa:preview:pa_u21" not in stored
    assert told == [({"u21"}, [COMPUTER_TOPIC])] * 2
