"""Webhook messages reach any backend process: taking, queueing and session creation across them.

Each "process" here is its own database session (and thread); in-process state is cleared or not
consulted, as in a second process.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest
from core.chat.admission.sequencer import ChatBusyError
from core.foundation.db.engine import Base
from core.foundation.db.models import ChatSession
from core.foundation.infra.time import utc_now
from integrations.channels import inbound, inbound_observation, inbound_sessions, inbound_state
from integrations.channels.models import ChannelInboundReceipt
from integrations.channels.relay_dispatch import _purge_finished
from integrations.channels.repository import ChannelConnectionRepository
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory
from tests.integrations.channels.bot_support import _inbound, _mk_conn
from tests.postgres_support import engine_for


@pytest.fixture(params=["sqlite", "postgresql"])
def factory(request, tmp_path):
    with engine_for(request.param, tmp_path) as engine:
        Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine)
        with factory() as db:
            _mk_conn(db)
        yield factory


def _in_processes(factory, count, work):
    """Run ``work(db)`` at the same moment on ``count`` sessions."""
    start = Barrier(count)

    def one(_):
        with factory() as db:
            start.wait()
            return work(db)

    with ThreadPoolExecutor(count) as pool:
        return list(pool.map(one, range(count)))


def test_one_process_takes_a_message_pushed_twice(factory):
    taken = _in_processes(factory, 4, lambda db: inbound_sessions.claim_message(db, "chan_in", "m1"))
    assert sorted(taken) == [False, False, False, True]
    with factory() as db:
        assert inbound_sessions.claim_message(db, "chan_in", "m2")
        assert inbound_sessions.claim_message(db, "chan_other", "m1")


def test_a_second_push_in_another_process_is_not_answered(factory, monkeypatch):
    share_factory(monkeypatch, factory)
    monkeypatch.setattr(inbound, "SessionLocal", factory)
    answered = []

    async def process(msg):
        answered.append(msg.message_id)

    monkeypatch.setattr(inbound, "process_inbound", process)
    for _ in range(2):
        inbound_state.seen_message_ids.clear()  # another process remembers nothing
        asyncio.run(inbound.handle_inbound(_inbound("p", "p2p", mid="pushed-twice")))
    assert answered == ["pushed-twice"]


def test_receipts_are_forgotten_after_a_week(factory):
    with factory() as db:
        db.add(ChannelInboundReceipt(receipt_id="old", received_at=utc_now() - timedelta(days=8)))
        db.add(ChannelInboundReceipt(receipt_id="new"))
        db.commit()
    _purge_finished(factory)
    with factory() as db:
        assert [row.receipt_id for row in db.query(ChannelInboundReceipt)] == ["new"]


def test_two_first_messages_share_one_session(factory):
    if factory.kw["bind"].dialect.name == "sqlite":
        pytest.skip("SQLite deployments run one process; conv_locks serializes it")

    def create(db):
        conn = ChannelConnectionRepository(db).get_by_id("chan_in")
        return inbound_sessions.find_or_create_session(db, conn, _inbound("p", "p2p")).chat_id

    assert len(set(_in_processes(factory, 4, create))) == 1


def test_new_conversation_clears_every_leftover_session(factory):
    with factory() as db:
        conn = ChannelConnectionRepository(db).get_by_id("chan_in")
        for number in (2, 1):
            db.add(ChatSession(
                chat_id=f"chat-{number}", user_id="u_o", title="t", channel_id="chan_in",
                external_conversation_id="p", created_at=utc_now() + timedelta(seconds=number)))
        db.commit()
        assert inbound_sessions.active_session(db, "chan_in", "p").chat_id == "chat-1"
        inbound_sessions.reset_session(db, conn, _inbound("p", "p2p"))
        assert inbound_sessions.active_session(db, "chan_in", "p") is None


def test_observing_keeps_what_the_web_page_wrote_meanwhile(factory):
    with factory() as db, factory() as web:
        conn = ChannelConnectionRepository(db).get_by_id("chan_in")
        session = inbound_sessions.find_or_create_session(db, conn, _inbound("g", "group"))
        page = web.get(ChatSession, session.chat_id)
        page.extra_data = {**page.extra_data, "loaded_plugins": ["x"]}
        web.commit()
        inbound_observation.record_observed_batch(db, session, [{"n": "a", "t": "1"}], {})
        with factory() as other:
            inbound_observation.record_observed_batch(
                other, other.get(ChatSession, session.chat_id), [{"n": "b", "t": "2"}], {})
        drained = inbound_observation.drain_observed(db, session)
        assert [item["t"] for item in drained] == ["1", "2"]
        assert session.extra_data["loaded_plugins"] == ["x"] and session.extra_data["observed"] == []


def test_a_message_waits_while_another_process_answers(monkeypatch):
    """It used to fail with "please try again later" and was lost."""
    busy = [True, True, False]
    admitted = []

    async def in_session(fn, *args):
        if fn.__name__ == "_is_busy":
            return busy.pop(0)
        admitted.append(len(busy))
        if len(admitted) == 1:
            raise ChatBusyError(SimpleNamespace(run_id="r", message_id="m", status="running"))
        return "accepted"

    monkeypatch.setattr(inbound, "run_in_session", in_session)
    monkeypatch.setattr(inbound, "BUSY_POLL_S", 0)
    assert asyncio.run(inbound._admit_in_turn(_inbound("p", "p2p"), "chat", "hi", [])) == "accepted"
    assert admitted == [3, 0]


def test_waiting_for_a_conversation_ends(monkeypatch):
    async def in_session(fn, *args):
        raise ChatBusyError(SimpleNamespace(run_id="r", message_id="m", status="running"))

    monkeypatch.setattr(inbound, "run_in_session", in_session)
    monkeypatch.setattr(inbound, "BUSY_WAIT_S", 0)
    with pytest.raises(ChatBusyError):
        asyncio.run(inbound._admit_in_turn(_inbound("p", "p2p"), "chat", "hi", []))
