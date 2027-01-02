"""Cross-process source of truth for session-to-sandbox bindings and leases."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from contextvars import ContextVar
from typing import AsyncIterator, Callable, Optional, Tuple

from core.foundation.config.settings import settings
from core.foundation.infra.ephemeral import get_ephemeral_state
from core.workspace.sandbox.errors import SandboxError

logger = logging.getLogger(__name__)

_KEY = "jx:sandbox:session:{session_id}"
_LOCK_KEY = "jx:sandbox:claim:{session_id}"
_REVERSE_KEY = "jx:sandbox:bound:{sandbox_id}"
_TRACK_KEY = "jx:sandbox:tracked:{sandbox_id}"

_LOCK_TTL_S = 180
_TRACK_TTL_S = 180
_POLL_MIN_S = 0.05
_POLL_MAX_S = 0.5
_LOCK_RENEW_INTERVAL_S = 60

_expected_sandbox_id = ContextVar("expected_sandbox_id", default=None)
_lease_state: ContextVar[Optional[dict]] = ContextVar("sandbox_claim_lease", default=None)


@contextlib.contextmanager
def bind(sandbox_id):
    """Background work inside may use this bound sandbox, never allocate a replacement."""
    token = _expected_sandbox_id.set(sandbox_id)
    try:
        yield
    finally:
        _expected_sandbox_id.reset(token)


def require_available(sandbox_id, *, stale=False):
    expected = _expected_sandbox_id.get()
    if expected and (sandbox_id != expected or stale):
        raise SandboxError("Bound sandbox is no longer available")


def _binding_ttl_s() -> int:
    return max(120, int(settings.sandbox.idle_ttl_s) * 2)


async def _read(session_id: str) -> Optional[Tuple[str, float]]:
    raw = await get_ephemeral_state().get(_KEY.format(session_id=session_id))
    if not raw:
        return None
    try:
        entry = json.loads(raw)
        return str(entry["sandbox_id"]), float(entry["active_at"])
    except Exception:  # noqa: BLE001
        logger.warning("[sandbox-registry] unreadable binding for %s", session_id)
        return None


def claim_valid() -> bool:
    state = _lease_state.get()
    while state is not None:
        if not state["valid"]:
            return False
        state = state.get("parent")
    return True


def _start_lease_heartbeat(
    state, key: str, token: str, ttl: int, owner: Optional[asyncio.Task], on_lost: Callable[[], None],
) -> asyncio.Task:
    async def _loop() -> None:
        while True:
            await asyncio.sleep(min(_LOCK_RENEW_INTERVAL_S, ttl / 3))
            try:
                retained = await asyncio.wait_for(
                    state.compare_exchange(key, token, token, ttl=ttl), timeout=ttl / 3,
                )
            except Exception:
                retained = False
            if not retained:
                on_lost()
                if owner is not None:
                    owner.cancel()
                return

    return asyncio.create_task(_loop())


@contextlib.asynccontextmanager
async def claim(session_id: str) -> AsyncIterator[None]:
    """Acquire a renewable cross-process claim for a session."""
    ttl = max(_LOCK_TTL_S, 2 * getattr(settings.sandbox, "opensandbox_request_timeout_s", 120) + 60)
    state, key, token = get_ephemeral_state(), _LOCK_KEY.format(session_id=session_id), uuid.uuid4().hex
    deadline, delay = time.monotonic() + ttl, _POLL_MIN_S
    while not await state.hold(key, token, ttl=ttl):
        if time.monotonic() > deadline:
            raise TimeoutError(f"sandbox session claim timed out: {session_id}")
        await asyncio.sleep(delay)
        delay = min(delay * 2, _POLL_MAX_S)

    owner = asyncio.current_task()
    lease_lost = False
    parent = _lease_state.get()
    if parent is not None and parent.get("owner") is not owner:
        parent = None
    lease = {"valid": True, "parent": parent, "key": key, "token": token, "owner": owner}
    context_token = _lease_state.set(lease)

    def _on_lost() -> None:
        nonlocal lease_lost
        lease_lost = True
        lease["valid"] = False

    heartbeat = _start_lease_heartbeat(state, key, token, ttl, owner, _on_lost)
    try:
        yield
    except asyncio.CancelledError:
        if lease_lost:
            if owner is not None:
                owner.uncancel()
            raise RuntimeError(f"sandbox session claim lost: {session_id}") from None
        raise
    finally:
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await heartbeat
        with contextlib.suppress(Exception):
            await state.release(key, token)
        _lease_state.reset(context_token)


async def lookup(session_id: str) -> Optional[str]:
    entry = await _read(session_id)
    return entry[0] if entry else None


async def remember(session_id: str, sandbox_id: str) -> None:
    await _publish_binding(session_id, sandbox_id, time.time())


def _binding_guards() -> dict[str, str]:
    if not claim_valid():
        raise RuntimeError("sandbox binding lease lost")
    guards, lease = {}, _lease_state.get()
    while lease is not None:
        guards[lease["key"]] = lease["token"]
        lease = lease.get("parent")
    return guards


def _binding_lease_lost() -> None:
    lease = _lease_state.get()
    while lease is not None:
        lease["valid"] = False
        lease = lease.get("parent")
    raise RuntimeError("sandbox binding lease lost")


async def _publish_binding(session_id: str, sandbox_id: str, active_at: float) -> None:
    published = await get_ephemeral_state().mutate_if(
        _binding_guards(),
        {
            _KEY.format(session_id=session_id): json.dumps({"sandbox_id": str(sandbox_id), "active_at": active_at}),
            _REVERSE_KEY.format(sandbox_id=sandbox_id): session_id,
        },
        ttl=_binding_ttl_s(),
    )
    if not published:
        _binding_lease_lost()


async def renew_binding(session_id: str, sandbox_id: str) -> bool:
    entry = await _read(session_id)
    if entry is None or entry[0] != str(sandbox_id):
        return False
    await _publish_binding(session_id, sandbox_id, entry[1])
    return True


async def forget(session_id: str, sandbox_id: str) -> None:
    state, key = get_ephemeral_state(), _KEY.format(session_id=session_id)
    raw = await state.get(key)
    if not raw:
        return
    try:
        if str(json.loads(raw)["sandbox_id"]) != str(sandbox_id):
            return
    except (ValueError, KeyError, TypeError):
        return
    reverse = _REVERSE_KEY.format(sandbox_id=sandbox_id)
    reverse_value = await state.get(reverse)
    guards = {**_binding_guards(), key: raw, reverse: reverse_value}
    remove = (key, reverse) if reverse_value == session_id else (key,)
    if not await state.mutate_if(guards, {}, remove=remove, ttl=_binding_ttl_s()):
        _binding_lease_lost()


async def bound_session(sandbox_id: str) -> Optional[str]:
    sid = await get_ephemeral_state().get(_REVERSE_KEY.format(sandbox_id=sandbox_id))
    if not sid:
        return None
    entry = await _read(sid)
    return sid if entry and entry[0] == str(sandbox_id) else None


async def in_use_elsewhere(session_id: str, idle_threshold_s: float) -> bool:
    try:
        entry = await _read(session_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sandbox-registry] %s 最后使用时间读取失败，本轮跳过回收：%s", session_id, exc)
        return True
    return entry is not None and (time.time() - entry[1]) < idle_threshold_s


async def used_since(session_id: str, since: float) -> bool:
    try:
        entry = await _read(session_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sandbox-registry] %s 最后使用时间读取失败：%s", session_id, exc)
        return True
    return entry is None or entry[1] > since


async def track(sandbox_id: str, worker_token: str) -> bool:
    return await get_ephemeral_state().hold(_TRACK_KEY.format(sandbox_id=sandbox_id), worker_token, ttl=_TRACK_TTL_S)


@contextlib.asynccontextmanager
async def destruction_guard(sandbox_id: str, expected_owner: Optional[str] = None) -> AsyncIterator[bool]:
    """Hold an independent renewable destruction lease until the call finishes."""
    ttl = max(_TRACK_TTL_S, getattr(settings.sandbox, "opensandbox_request_timeout_s", 120) + 60)
    token, key, state = uuid.uuid4().hex, _TRACK_KEY.format(sandbox_id=sandbox_id), get_ephemeral_state()
    acquired = completed = lease_lost = False
    owner, heartbeat = asyncio.current_task(), None

    def _on_lost() -> None:
        nonlocal lease_lost
        lease_lost = True

    try:
        if claim_valid() and not await bound_session(sandbox_id):
            # Take the tracker over from its expected owner, or take a free one.
            acquired = (
                expected_owner is not None
                and await state.compare_exchange(key, expected_owner, token, ttl=ttl)
            ) or await state.hold(key, token, ttl=ttl)
        if acquired:
            heartbeat = _start_lease_heartbeat(state, key, token, ttl, owner, _on_lost)
        yield bool(acquired and claim_valid() and not await bound_session(sandbox_id))
        if lease_lost:
            raise RuntimeError(f"sandbox destruction lease lost: {sandbox_id}")
        completed = True
    except asyncio.CancelledError:
        if lease_lost:
            if owner is not None:
                owner.uncancel()
            raise RuntimeError(f"sandbox destruction lease lost: {sandbox_id}") from None
        raise
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await heartbeat
        if acquired and completed:
            try:
                await untrack(sandbox_id, token)
            except Exception as exc:
                logger.warning("[sandbox-registry] destruction lease cleanup failed %s: %s", sandbox_id, exc)


async def untrack(sandbox_id: str, worker_token: str) -> None:
    await get_ephemeral_state().release(_TRACK_KEY.format(sandbox_id=sandbox_id), worker_token)


async def tracked_owner(sandbox_id: str) -> Optional[str]:
    return await get_ephemeral_state().get(_TRACK_KEY.format(sandbox_id=sandbox_id))


@contextlib.asynccontextmanager
async def creation_guard() -> AsyncIterator[str]:
    token = uuid.uuid4().hex
    async with claim(f"creating:{token}"):
        yield token


async def creation_pending(token: str) -> bool:
    return bool(await get_ephemeral_state().get(_LOCK_KEY.format(session_id=f"creating:{token}")))


async def bindings():
    prefix, state, entries = _KEY.split("{")[0], get_ephemeral_state(), []
    for key in await state.keys(prefix):
        session_id = key[len(prefix):]
        entry = await _read(session_id)
        if entry is not None:
            entries.append((session_id, entry[0], entry[1]))
    return entries
