"""Tell watchers in any process that some durable state changed.

A *key* names one piece of state and is built by one function per domain: a
run's steer queue (:func:`steer_key`), a chat's command notices
(:func:`command_notice_key`), a chat's job ledger (:func:`job_ledger_key`).
The database stays the only authority on that state. This module only says
*when* a watcher should look: a writer announces the key after its commit
(:func:`announce_on_commit`), which bumps a per-key version, and a watcher
(:class:`Gate`) asks the database only after the version it last checked has
moved.

The writer can be any API process while the watcher runs in another one.
Wherever Redis is configured (the only place more than one process can serve,
see :mod:`core.infra.worker_count`) the announcement is also published on one
channel, and each process keeps one subscriber thread that bumps its local
keys for announcements made by other processes (its own were bumped when they
were announced). Pub/sub does not store messages, so every (re)subscribe bumps every
local key once: whatever was announced while nobody listened is found by that
one look. An announcement the publisher could not send stays in its outbox
and is sent once Redis answers again, so a failure on the publishing side
only delays the wake-up, like one on the listening side. A watcher also always
looks once when it starts, which covers state written before it watched.

Both Redis sides run on their own daemon threads with a synchronous client:
the writing path never waits on Redis, and the subscriber belongs to no event
loop (sub-agents and tests run short-lived loops; a loop-bound subscriber
would die with whichever loop happened to start it).
"""

from __future__ import annotations

import asyncio
import os
import queue
import threading
import time
import uuid
import weakref
from typing import Optional

from sqlalchemy import event
from sqlalchemy.orm import Session

from core.config.settings import settings
from core.infra.logging import get_logger
from core.infra.redis import create_sync_client, redis_configured

logger = get_logger(__name__)

_CHANNEL = "jx:change-signal"
# Pause before trying Redis again; only paid while it is unreachable. Nothing
# is lost by waiting: unsent announcements stay queued and every resubscribe
# re-checks every local key.
_RETRY_DELAY_SECONDS = 1.0
# session.info entry: keys to announce once the session's outermost transaction commits.
_PENDING = "_change_signal_pending"


def steer_key(run_id: str) -> str:
    """Moves when a steer for ``run_id`` is accepted."""
    return f"steer:{run_id}"


def command_notice_key(user_id: str, chat_id: str) -> str:
    """Moves when one of the chat's command completion notices turns pending."""
    return f"command-notice:{user_id}:{chat_id}"


def job_ledger_key(user_id: str, chat_id: str) -> str:
    """Moves when one of the chat's jobs is created, started, resumed or ended, or an
    item of a job that is not running changes status."""
    return f"job-ledger:{user_id}:{chat_id}"


class Signal:
    """A key's change counter, shared by every watcher of that key in this process."""

    __slots__ = ("version", "_waiters", "__weakref__")

    def __init__(self) -> None:
        self.version = 0
        self._waiters: set = set()

    async def wait(self, seen: int, *, deadline: Optional[float] = None) -> None:
        """Return once ``version`` differs from ``seen`` or ``deadline``
        (``time.monotonic()``) has passed."""
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        entry = (loop, future)
        with _lock:
            if self.version != seen:
                return
            self._waiters.add(entry)
        try:
            timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
            await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            with _lock:
                self._waiters.discard(entry)


class Gate:
    """When one watcher must look at a key's state again.

    ``moved()`` gives the version to look at while it differs from the last
    ``settle``; after a look that leaves nothing to act on, ``settle(version)``
    with the version ``moved()`` gave, so an announcement made during the look
    still causes the next one. ``rearm()`` makes the next ``moved()`` look again
    whatever the version (more may wait than one look took).
    """

    def __init__(self, key: str) -> None:
        self.signal = watch(key)
        self._settled: Optional[int] = None

    def moved(self) -> Optional[int]:
        version = self.signal.version
        return None if version == self._settled else version

    def settle(self, version: int) -> None:
        self._settled = version

    def rearm(self) -> None:
        self._settled = None


_lock = threading.Lock()
_signals: "weakref.WeakValueDictionary[str, Signal]" = weakref.WeakValueDictionary()
# Redis side of this process: (pid, outbox for the publisher thread). The pid
# makes a forked child start its own threads instead of trusting its parent's.
_bridge: Optional[tuple] = None


def watch(key: str) -> Signal:
    """The signal for ``key``; hold it for as long as the key is watched."""
    with _lock:
        signal = _signals.get(key)
        if signal is None:
            signal = _signals[key] = Signal()
    if redis_configured():
        _redis_bridge()
    return signal


def announce(key: str) -> None:
    """A change to ``key`` was committed. Safe from any thread; never blocks on Redis."""
    _wake([key])
    if redis_configured():
        _redis_bridge().put(key)


def announce_on_commit(session: Session, key: str) -> None:
    """Announce ``key`` once ``session``'s outermost transaction commits.

    A rollback drops it, and a savepoint release does not announce: watchers
    look only once the change is durable. Repeated calls in one transaction
    announce once.
    """
    session.connection()  # begin it, so that rolling it back drops the key
    session.info.setdefault(_PENDING, {})[key] = None


@event.listens_for(Session, "after_commit")
def _announce_committed(session: Session) -> None:
    if session.in_nested_transaction():
        return  # a savepoint release: the outer commit announces
    for key in session.info.pop(_PENDING, ()):
        announce(key)


@event.listens_for(Session, "after_transaction_end")
def _drop_uncommitted(session: Session, transaction) -> None:
    if transaction.parent is None:
        session.info.pop(_PENDING, None)


def _wake(keys) -> None:
    """Bump the named local keys (``None``: every local key) and wake their waiters."""
    with _lock:
        signals = list(_signals.values()) if keys is None else [_signals.get(k) for k in keys]
        entries = []
        for signal in signals:
            if signal is not None:
                signal.version += 1
                entries.extend(signal._waiters)
    for loop, future in entries:
        try:
            loop.call_soon_threadsafe(_settle, future)
        except RuntimeError:  # that waiter's loop is closed; nobody waits there any more
            pass


def _settle(future: asyncio.Future) -> None:
    if not future.done():
        future.set_result(None)


def _redis_bridge() -> "queue.SimpleQueue[str]":
    """Start this process's publisher and subscriber threads once; returns the outbox.

    Both share a token naming this process on the channel, so the subscriber
    skips the announcements its own process already woke locally.
    """
    global _bridge
    pid = os.getpid()
    with _lock:
        if _bridge is not None and _bridge[0] == pid:
            return _bridge[1]
        outbox: "queue.SimpleQueue[str]" = queue.SimpleQueue()
        _bridge = (pid, outbox)
    token = uuid.uuid4().hex
    threading.Thread(target=_publish_forever, args=(outbox, token), name="change-signal-publisher", daemon=True).start()
    threading.Thread(target=_listen_forever, args=(token,), name="change-signal-listener", daemon=True).start()
    return outbox


def _publish_forever(outbox: "queue.SimpleQueue[str]", token: str) -> None:
    """Publish announced keys as ``"<token> <key>"``, in order, off every event
    loop and request thread.

    A key whose publish fails stays queued (once, however often it is announced
    meanwhile) and is sent when Redis answers again. The client is made inside
    the retry, so a failure to even build one (a malformed URL, say) is retried
    like a failed publish instead of ending the thread with the outbox undrained.
    """
    client = None
    unsent: dict[str, None] = {}
    healthy = True
    while True:
        if not unsent:
            unsent[outbox.get()] = None
        while True:
            try:
                unsent[outbox.get_nowait()] = None
            except queue.Empty:
                break
        try:
            if client is None:
                client = create_sync_client()
            for key in list(unsent):
                client.publish(_CHANNEL, f"{token} {key}")
                del unsent[key]
        except Exception as exc:  # noqa: BLE001 - retried below; the watcher's first look remains
            if healthy:
                logger.warning("change_signal_publish_failed", pending=len(unsent), error=str(exc))
            healthy = False
            client = None
            time.sleep(_RETRY_DELAY_SECONDS)
            continue
        if not healthy:
            logger.info("change_signal_publisher_recovered")
        healthy = True


def _listen_forever(token: str) -> None:
    """Wake local keys other processes name on the channel; every (re)subscribe
    wakes them all. Messages carrying ``token`` are this process's own echoes:
    :func:`announce` already woke their key."""
    healthy = True
    while True:
        try:
            with create_sync_client().pubsub() as pubsub:
                pubsub.subscribe(_CHANNEL)
                while True:
                    message = pubsub.get_message(timeout=float(settings.redis.socket_timeout))
                    if message is None:
                        continue
                    if message.get("type") == "subscribe":
                        # A first subscribe, or redis-py's own resubscribe after a
                        # reconnect: whatever was published meanwhile never reached
                        # this process, so every local key is looked at once.
                        if not healthy:
                            logger.info("change_signal_listener_recovered")
                        healthy = True
                        _wake(None)
                    elif message.get("type") == "message" and message.get("data"):
                        sender, _, key = str(message["data"]).partition(" ")
                        if key and sender != token:
                            _wake([key])
        except Exception as exc:  # noqa: BLE001 - keep listening; resync on resubscribe
            if healthy:
                logger.warning("change_signal_listener_failed", error=str(exc))
            healthy = False
        time.sleep(_RETRY_DELAY_SECONDS)


__all__ = [
    "Gate",
    "Signal",
    "announce",
    "announce_on_commit",
    "command_notice_key",
    "job_ledger_key",
    "steer_key",
    "watch",
]
