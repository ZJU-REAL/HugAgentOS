"""Change announcements: in-process wake-ups and the cross-process Redis channel."""
import asyncio
import queue
import threading

import pytest

from core.infra import change_signal


@pytest.mark.asyncio
async def test_announce_wakes_waiters_of_that_run_only(monkeypatch):
    monkeypatch.setattr(change_signal, "redis_configured", lambda: False)
    mine, other = change_signal.watch("run-a"), change_signal.watch("run-b")
    waiter = asyncio.ensure_future(mine.wait(mine.version))
    idle = asyncio.ensure_future(other.wait(other.version))
    await asyncio.sleep(0)

    change_signal.announce("run-a")
    await asyncio.wait_for(waiter, timeout=5)
    await asyncio.sleep(0.01)
    assert not idle.done()
    idle.cancel()


@pytest.mark.asyncio
async def test_announce_from_another_thread_reaches_the_loop(monkeypatch):
    monkeypatch.setattr(change_signal, "redis_configured", lambda: False)
    signal = change_signal.watch("run-t")
    waiter = asyncio.ensure_future(signal.wait(signal.version))
    await asyncio.sleep(0)
    thread = threading.Thread(target=change_signal.announce, args=("run-t",))
    thread.start()
    await asyncio.wait_for(waiter, timeout=5)
    thread.join()


@pytest.mark.asyncio
async def test_wait_returns_at_the_deadline_without_an_announcement(monkeypatch):
    import time

    monkeypatch.setattr(change_signal, "redis_configured", lambda: False)
    signal = change_signal.watch("run-d")
    await asyncio.wait_for(signal.wait(signal.version, deadline=time.monotonic() + 0.02), timeout=5)


def test_signal_is_shared_while_watched_and_dropped_after(monkeypatch):
    import gc

    monkeypatch.setattr(change_signal, "redis_configured", lambda: False)
    first = change_signal.watch("run-w")
    assert change_signal.watch("run-w") is first
    del first
    gc.collect()
    assert "run-w" not in change_signal._signals


def _wait_until(predicate, timeout=5.0):
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_redis_bridge_wakes_runs_named_by_any_process_and_resyncs_on_subscribe(monkeypatch):
    """Real pub/sub round trip (fakeredis): a subscribe wakes every local run once,
    an announcement from another process wakes the named run, and this process's
    own announcement wakes its run locally, not again when it echoes back."""
    import fakeredis

    server = fakeredis.FakeServer()
    monkeypatch.setattr(change_signal, "create_sync_client", lambda: fakeredis.FakeRedis(server=server, decode_responses=True))
    monkeypatch.setattr(change_signal, "_bridge", None)
    # Both runs are watched before the bridge starts, so its first subscribe sees both.
    monkeypatch.setattr(change_signal, "redis_configured", lambda: False)
    a, b = change_signal.watch("run-x"), change_signal.watch("run-y")
    monkeypatch.setattr(change_signal, "redis_configured", lambda: True)
    assert change_signal.watch("run-x") is a
    other_process = fakeredis.FakeRedis(server=server, decode_responses=True)

    # The listener subscribed: every local run was woken once.
    assert _wait_until(lambda: a.version >= 1 and b.version >= 1)
    assert _wait_until(lambda: other_process.pubsub_numsub(change_signal._CHANNEL)[0][1] == 1)
    va, vb = a.version, b.version

    other_process.publish(change_signal._CHANNEL, "other-process run-x")
    assert _wait_until(lambda: a.version == va + 1)
    assert b.version == vb

    change_signal.announce("run-y")
    assert b.version == vb + 1  # local wake-up, before any Redis round trip
    # The echo arrives before this later message from another process, and is skipped.
    assert _wait_until(lambda: other_process.pubsub_numsub(change_signal._CHANNEL)[0][1] == 1)
    import time

    time.sleep(0.1)
    other_process.publish(change_signal._CHANNEL, "other-process run-x")
    assert _wait_until(lambda: a.version == va + 2)
    assert b.version == vb + 1


def test_announce_does_not_wait_for_an_unreachable_redis(monkeypatch):
    import time

    gate = threading.Event()

    class _Slow:
        def publish(self, *_args):
            gate.wait(5)

        def pubsub(self):
            raise ConnectionError("down")

    monkeypatch.setattr(change_signal, "redis_configured", lambda: True)
    monkeypatch.setattr(change_signal, "create_sync_client", lambda: _Slow())
    monkeypatch.setattr(change_signal, "_bridge", None)
    signal = change_signal.watch("run-slow")
    started = time.monotonic()
    change_signal.announce("run-slow")
    change_signal.announce("run-slow")
    assert time.monotonic() - started < 1
    assert signal.version >= 2
    gate.set()


def test_a_forked_child_starts_its_own_bridge(monkeypatch):
    starts = []
    monkeypatch.setattr(change_signal, "_bridge", None)
    monkeypatch.setattr(change_signal, "_publish_forever", lambda _outbox, _token: starts.append("publisher"))
    monkeypatch.setattr(change_signal, "_listen_forever", lambda _token: starts.append("listener"))
    first = change_signal._redis_bridge()
    assert change_signal._redis_bridge() is first
    assert _wait_until(lambda: sorted(starts) == ["listener", "publisher"])
    # State inherited from a parent process (another pid) is not trusted.
    inherited = queue.SimpleQueue()
    monkeypatch.setattr(change_signal, "_bridge", (-1, inherited))
    assert change_signal._redis_bridge() not in (first, inherited)
    assert _wait_until(lambda: len(starts) == 4)


def test_publisher_sends_each_announced_key_with_its_process_token(monkeypatch):
    sent = queue.SimpleQueue()

    class _Client:
        def publish(self, channel, data):
            sent.put((channel, data))

    monkeypatch.setattr(change_signal, "create_sync_client", lambda: _Client())
    outbox = queue.SimpleQueue()
    threading.Thread(target=change_signal._publish_forever, args=(outbox, "tok"), daemon=True).start()
    outbox.put("run-p")
    outbox.put("run-q")
    assert sent.get(timeout=5) == (change_signal._CHANNEL, "tok run-p")
    assert sent.get(timeout=5) == (change_signal._CHANNEL, "tok run-q")


def test_a_failed_publish_is_sent_once_redis_answers_again(monkeypatch):
    """Multi-worker: the accept runs on this worker and the run on another one
    whose subscriber stays connected. A publish that fails must not lose the
    wake-up; it is sent once Redis answers, once per run, with one warning per outage."""
    sent = queue.SimpleQueue()
    down = threading.Event()
    down.set()
    attempts = []

    class _Client:
        def publish(self, channel, data):
            attempts.append(data)
            if down.is_set():
                raise ConnectionError("redis down")
            sent.put((channel, data))

    class _Log:
        def __init__(self):
            self.events = []

        def warning(self, event, **_kw):
            self.events.append(event)

        def info(self, event, **_kw):
            self.events.append(event)

    log = _Log()
    monkeypatch.setattr(change_signal, "create_sync_client", lambda: _Client())
    monkeypatch.setattr(change_signal, "_RETRY_DELAY_SECONDS", 0.01)
    monkeypatch.setattr(change_signal, "logger", log)
    outbox = queue.SimpleQueue()
    threading.Thread(target=change_signal._publish_forever, args=(outbox, "tok"), daemon=True).start()
    outbox.put("run-p")
    assert _wait_until(lambda: len(attempts) >= 3)  # retried while down
    outbox.put("run-p")  # announced again meanwhile: still sent once
    outbox.put("run-q")
    down.clear()
    assert sent.get(timeout=5) == (change_signal._CHANNEL, "tok run-p")
    assert sent.get(timeout=5) == (change_signal._CHANNEL, "tok run-q")
    assert sent.empty()
    assert _wait_until(lambda: "change_signal_publisher_recovered" in log.events)
    assert log.events == ["change_signal_publish_failed", "change_signal_publisher_recovered"]


def test_tests_do_not_start_the_redis_bridge_by_default():
    """The test settings carry a REDIS_URL nothing listens on; the suite keeps the
    bridge off unless a test turns it on, so no thread retries it for the rest of
    the run (tests/conftest.py)."""
    change_signal.watch("run-default")
    change_signal.announce("run-default")
    assert change_signal.redis_configured() is False


def test_a_client_that_cannot_be_built_is_retried_not_fatal(monkeypatch):
    """Building the client can fail too (a malformed REDIS_URL): the publisher keeps
    draining its outbox, waits between tries instead of spinning, warns once, and
    sends everything once a client can be built."""
    sent = queue.SimpleQueue()
    builds = []
    broken = threading.Event()
    broken.set()

    class _Client:
        def publish(self, channel, data):
            sent.put((channel, data))

    def build():
        builds.append(1)
        if broken.is_set():
            raise ValueError("Redis URL must specify a scheme")
        return _Client()

    class _Log:
        def __init__(self):
            self.events = []

        def warning(self, event, **_kw):
            self.events.append(event)

        def info(self, event, **_kw):
            self.events.append(event)

    log = _Log()
    monkeypatch.setattr(change_signal, "create_sync_client", build)
    monkeypatch.setattr(change_signal, "_RETRY_DELAY_SECONDS", 0.05)
    monkeypatch.setattr(change_signal, "logger", log)
    outbox = queue.SimpleQueue()
    thread = threading.Thread(target=change_signal._publish_forever, args=(outbox, "tok"), daemon=True)
    thread.start()
    outbox.put("k1")
    assert _wait_until(lambda: len(builds) >= 2)
    import time

    time.sleep(0.2)
    assert len(builds) <= 8  # one try per retry delay, no spin
    assert thread.is_alive()
    outbox.put("k2")
    broken.clear()
    assert sent.get(timeout=5) == (change_signal._CHANNEL, "tok k1")
    assert sent.get(timeout=5) == (change_signal._CHANNEL, "tok k2")
    assert _wait_until(lambda: "change_signal_publisher_recovered" in log.events)
    assert log.events == ["change_signal_publish_failed", "change_signal_publisher_recovered"]


def test_gate_looks_once_per_change_and_again_after_rearm(monkeypatch):
    monkeypatch.setattr(change_signal, "redis_configured", lambda: False)
    gate = change_signal.Gate("gate-key")
    first = gate.moved()
    assert first is not None  # the first look
    gate.settle(first)
    assert gate.moved() is None
    change_signal.announce("gate-key")
    moved = gate.moved()
    assert moved == first + 1
    change_signal.announce("gate-key")  # announced during the look
    gate.settle(moved)
    assert gate.moved() == first + 2
    gate.settle(first + 2)
    gate.rearm()
    assert gate.moved() == first + 2


def _sessions():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=create_engine("sqlite://"))


def test_announce_on_commit_announces_once_after_the_outer_commit(monkeypatch):
    announced = []
    monkeypatch.setattr(change_signal, "announce", announced.append)
    with _sessions()() as db:
        change_signal.announce_on_commit(db, "k-commit")
        change_signal.announce_on_commit(db, "k-commit")
        with db.begin_nested():
            change_signal.announce_on_commit(db, "k-nested")
        assert announced == []  # the savepoint release does not announce
        db.commit()
        assert announced == ["k-commit", "k-nested"]
        db.commit()
    assert announced == ["k-commit", "k-nested"]


def test_a_rolled_back_transaction_does_not_announce(monkeypatch):
    announced = []
    monkeypatch.setattr(change_signal, "announce", announced.append)
    sessions = _sessions()
    with sessions() as db:
        change_signal.announce_on_commit(db, "k-rollback")
        db.rollback()
        db.commit()
    with sessions() as db:
        change_signal.announce_on_commit(db, "k-closed")  # closed without a commit
    with sessions() as db:
        db.commit()
    assert announced == []
