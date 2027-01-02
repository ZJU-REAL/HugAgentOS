"""Shared human decisions; only the owning tool coroutine performs an action.

Records have an absolute deadline and a short owner lease. API workers validate
against the shared request and atomically claim one decision. The owning waiter
polls the record, so correctness does not depend on delivery of a pub/sub signal.
No event-loop object or callable crosses a process boundary.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from urllib.parse import quote, unquote

from core.foundation.infra.ephemeral import get_ephemeral_state
from core.foundation.infra.logging import run_id_var
from core.foundation.observability.request_links import link_request

_PREFIX = "human-interaction:v1:"
_POLL = 0.2
_LEASE = 30
# How often a waiting call checks whether the account's policy answers for the user by now.
_POLICY_POLL = 1.0


def _key(kind, chat_id, request_id=""):
    return f"{_PREFIX}{kind}:{quote(chat_id, safe='')}:{request_id}"


def _ttl(record):
    return max(1, math.ceil(record["expires_at"] - time.time()) + 60)


def _live(record):
    now = time.time()
    return record["expires_at"] > now and record["lease_until"] > now


async def register(kind, chat_id, request_id, info, timeout):
    now = time.time()
    record = dict(
        info=info,
        created_at=now,
        expires_at=now + timeout,
        lease_until=now + _LEASE,
        decision=None,
        run_id=run_id_var.get(),  # registered by the waiting tool, inside its run's worker task
    )
    await get_ephemeral_state().put(
        _key(kind, chat_id, request_id), json.dumps(record), ttl=_ttl(record)
    )


async def read(kind, chat_id, request_id):
    raw = await get_ephemeral_state().get(_key(kind, chat_id, request_id))
    return json.loads(raw) if raw else None


async def _pending_records(prefix):
    """``(key, record)`` of every open request under ``prefix``, oldest first."""
    store = get_ephemeral_state()
    found = await store.get_many(await store.keys(prefix))
    records = [(key, json.loads(raw)) for key, raw in found.items()]
    records = [item for item in records if _live(item[1]) and item[1]["decision"] is None]
    return sorted(records, key=lambda item: item[1]["created_at"])


async def pending(kind, chat_id):
    return [record["info"] for _, record in await _pending_records(_key(kind, chat_id))]


async def pending_by_chat(kind):
    """The open requests of every chat, in one pass over the store."""
    prefix, chats = f"{_PREFIX}{kind}:", {}
    for key, record in await _pending_records(prefix):
        chats.setdefault(unquote(key[len(prefix) :].split(":", 1)[0]), []).append(record["info"])
    return dict(sorted(chats.items()))


async def decide(kind, chat_id, request_id, decision):
    """First valid claimant wins, including answer/cancel/deadline races."""
    store = get_ephemeral_state()
    key = _key(kind, chat_id, request_id)
    while True:
        raw = await store.get(key)
        if raw is None:
            return False
        record = json.loads(raw)
        if not _live(record) or record["decision"] is not None:
            return False
        record["decision"] = decision
        if await store.compare_exchange(key, raw, json.dumps(record), ttl=_ttl(record)):
            await link_request(record.get("run_id") or "", f"answer:{kind}")
            return True


async def wait(kind, chat_id, request_id, timeout, *, policy=None):
    """Return the shared decision; ``{"outcome": "timeout"}`` when nobody decided in time.

    Renew only our own pending record. A concurrent answer always wins over
    renewal. A dead worker's unanswered cards disappear after its lease ends.
    """
    store = get_ephemeral_state()
    key = _key(kind, chat_id, request_id)
    clock = asyncio.get_running_loop().time
    deadline, policy_check = clock() + timeout, 0.0
    while True:
        raw = await store.get(key)
        if raw is None:
            raise RuntimeError("Human interaction state disappeared while waiting")
        record = json.loads(raw)
        if record["decision"] is not None:
            return record["decision"]
        if policy is not None and clock() >= policy_check:
            policy_check = clock() + _POLICY_POLL
            if await policy(chat_id, request_id, record["info"]):
                continue
        remaining = deadline - clock()
        if remaining <= 0:
            # A timeout must not discard a concurrently accepted answer.
            if await store.compare_exchange(
                key,
                raw,
                json.dumps({**record, "decision": {"outcome": "timeout"}}),
                ttl=_ttl(record),
            ):
                return {"outcome": "timeout"}
            continue
        if record["lease_until"] - time.time() < _LEASE / 2:
            record["lease_until"] = time.time() + _LEASE
            await store.compare_exchange(key, raw, json.dumps(record), ttl=_ttl(record))
        await asyncio.sleep(min(_POLL, remaining))


async def remove(kind, chat_id, request_id):
    await get_ephemeral_state().drop(_key(kind, chat_id, request_id))
