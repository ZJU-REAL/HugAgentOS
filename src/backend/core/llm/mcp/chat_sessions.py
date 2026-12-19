"""Chat-scoped MCP sessions kept between that chat's runs, for both transports.

A session is keyed by the trusted executing user, chat and capability scope plus the
server's connection configuration, and belongs to the event loop that opened it. Runs
hold counted leases; the call gate inside the session orders writes, so a run never
waits for another run to finish. A session released by its last run waits for the
chat's next turn and closes after ``_IDLE_SECONDS`` without one. A later run gets it only
after one ``tools/list`` on it still returns the listing the run is built on.

STDIO sessions are processes: their count is capped and an open beyond the cap fails,
as it always has. HTTP sessions are never refused; only idle ones are trimmed, oldest
first, so a busy process keeps the connections of its most recently active chats.
"""
import asyncio
import contextvars
import time
from dataclasses import dataclass

from core.infra.background import spawn
from core.infra.hashing import stable_json_hash
from core.llm.mcp.client import connection_config, is_http_cfg

# Human reply gaps run to minutes; a turn after one should find its connections open.
_IDLE_SECONDS = 600.0
MAX_SESSIONS = 32
MAX_USER_SESSIONS = 4
_MAX_IDLE_HTTP_SESSIONS = 1024
_entries = {}


class CapacityReached(RuntimeError):
    """No STDIO process may start now; says nothing about the server itself."""


@dataclass
class Entry:
    key: tuple
    loop: object
    http: bool
    session: object = None
    opening: asyncio.Task | None = None
    expiry: asyncio.Task | None = None
    holders: int = 0
    idle_at: float = 0.0
    retired: bool = False

    @property
    def idle(self):
        return self.holders == 0 and self.opening is None

    def detach(self):
        """Stop handing this session out; its holders keep it until they release."""
        if _entries.get(self.key) is self:
            del _entries[self.key]
        self.retired = True
        if self.expiry is not None:
            self.expiry.cancel()
            self.expiry = None


class Lease:
    def __init__(self, entry):
        self.entry, self.session = entry, entry.session
        self._released = False

    async def release(self, *, abort=False):
        if self._released:
            return
        self._released = True
        entry = self.entry
        entry.holders -= 1
        if abort or self.session.stopped:
            entry.detach()
        if entry.holders:
            return
        if entry.retired:
            await self.session.close()
        else:
            _park(entry)


async def _expire(entry):
    await asyncio.sleep(_IDLE_SECONDS)
    if entry.idle and _entries.get(entry.key) is entry:
        entry.detach()
        await entry.session.close()


def _close_on_owner(entry):
    """Close an entry's session in the event loop that owns it, from wherever this runs."""
    session = entry.session
    if session is None or entry.loop.is_closed():
        return
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if entry.loop is running:
        spawn(session.close(), name="mcp_session_close")
    else:
        entry.loop.call_soon_threadsafe(lambda: spawn(session.close(), name="mcp_session_close"))


def _drop(entry):
    """Stop handing an entry out; close its session now unless a run still holds it."""
    entry.detach()
    if entry.idle:
        _close_on_owner(entry)


def _prune():
    """Forget sessions of event loops that have ended; their tasks ended with the loop."""
    for entry in [e for e in list(_entries.values()) if e.loop.is_closed()]:
        entry.detach()


async def _reclaim(user):
    """Make room for one more STDIO process, closing idle ones oldest-first."""
    _prune()
    while True:
        processes = [e for e in list(_entries.values()) if not e.http]
        user_entries = [e for e in processes if e.key[0] == user]
        if len(user_entries) >= MAX_USER_SESSIONS:
            candidates = user_entries
        elif len(processes) >= MAX_SESSIONS:
            candidates = processes
        else:
            return
        idle = [e for e in candidates if e.idle]
        if not idle:
            raise CapacityReached("MCP STDIO session capacity reached")
        victim = min(idle, key=lambda e: e.idle_at)
        victim.detach()
        if victim.loop is asyncio.get_running_loop():
            await victim.session.close()
        else:
            _close_on_owner(victim)


def _trim_idle_http():
    if len(_entries) <= _MAX_IDLE_HTTP_SESSIONS:
        return
    _prune()
    idle = sorted((e for e in list(_entries.values()) if e.http and e.idle and e.session is not None),
                  key=lambda e: e.idle_at)
    for victim in idle[:max(0, len(idle) - _MAX_IDLE_HTTP_SESSIONS)]:
        _drop(victim)


def _key(scope, name, cfg):
    plain = connection_config(cfg)
    if not is_http_cfg(cfg):
        from mcp.client.stdio import get_default_environment
        plain["env"] = get_default_environment() | (cfg.get("env") or {})
    return (*scope, name, stable_json_hash(plain))


def _park(entry):
    """An unheld session waits out its idle period, or closes now if it was retired."""
    if entry.retired:
        spawn(entry.session.close(), name="mcp_session_close")
        return
    entry.idle_at = time.monotonic()
    # A fresh context: the idle timer must not keep the releasing run's ContextVars alive.
    entry.expiry = asyncio.get_running_loop().create_task(_expire(entry), context=contextvars.Context())
    if entry.http:
        _trim_idle_http()


async def _open(entry, name, cfg):
    from core.llm.mcp.session import Session
    try:
        session = await Session.open(name, cfg)
    except BaseException:
        if entry.opening is asyncio.current_task():
            entry.opening = None
            entry.detach()
        raise
    entry.opening = None
    entry.session = session
    if entry.retired:
        await session.close()
        raise RuntimeError("MCP chat session was revoked")
    if entry.holders == 0:
        _park(entry)
    return session


def _retire_replaced(key):
    """A changed configuration of the same server in the same scope replaces its session."""
    for old in [e for k, e in list(_entries.items()) if k[:-1] == key[:-1] and k != key]:
        _drop(old)


def _hold(entry):
    if entry.expiry is not None:
        entry.expiry.cancel()
        entry.expiry = None
    entry.holders += 1


def _current(key):
    """This loop's live entry for ``key``, dropping one that can no longer be handed out."""
    entry = _entries.get(key)
    if entry is None:
        return None
    if entry.loop.is_closed():
        entry.detach()
        return None
    if entry.loop is not asyncio.get_running_loop():
        return None
    if entry.retired or entry.session is not None and (entry.session.stopped or entry.session.lists_changed):
        _drop(entry)
        return None
    return entry


async def reuse(scope, name, cfg, signature):
    """A lease on the chat's open session for this server when it lists the tools whose
    ``tool_signature`` is ``signature`` (one tools/list, no handshake), else None.

    A session that lists anything else, or no longer answers, is retired."""
    key = _key(scope, name, cfg)
    _retire_replaced(key)
    entry = _current(key)
    if entry is None or entry.session is None or signature is None:
        if entry is not None and entry.session is not None:
            _drop(entry)  # nothing current to check it against: list the server afresh
        return None
    _hold(entry)
    lease = Lease(entry)
    try:
        usable = await entry.session.still_lists(signature)
    except BaseException:
        await lease.release()
        raise
    if usable:
        return lease
    await lease.release(abort=True)
    return None


def adopt(scope, name, cfg, session):
    """Keep a run's newly connected HTTP session for the chat's later runs.

    Returns the run's lease on it, or None when the chat already has a session for this
    server; the run then closes its own session as before. Processes are not adopted:
    they only start through ``acquire``, under the STDIO caps."""
    if not is_http_cfg(cfg):
        return None
    key = _key(scope, name, cfg)
    _current(key)  # drops this loop's entry for the key if it can no longer be handed out
    if key in _entries:
        return None
    _retire_replaced(key)
    entry = _entries[key] = Entry(key, asyncio.get_running_loop(), True, session=session)
    _hold(entry)
    return Lease(entry)


async def acquire(scope, name, cfg):
    # Scope contains trusted executing user, chat and capability scope, not remote metadata.
    key = _key(scope, name, cfg)
    _retire_replaced(key)
    entry = _current(key)
    if entry is None:
        if key in _entries:
            # Another event loop's session for the same chat (a run on its own loop):
            # it cannot be shared, so this run gets a session of its own.
            from core.llm.mcp.session import Session
            return _Unpooled(await Session.open(name, cfg))
        if not is_http_cfg(cfg):
            await _reclaim(scope[0])
        entry = _entries.setdefault(key, Entry(key, asyncio.get_running_loop(), is_http_cfg(cfg)))
    _hold(entry)
    try:
        if entry.session is None:
            if entry.opening is None:
                entry.opening = asyncio.create_task(_open(entry, name, cfg), name=f"mcp-open:{name}")
            await asyncio.shield(entry.opening)
        if entry.retired or entry.session.stopped:
            raise RuntimeError("MCP chat session was revoked")
        return Lease(entry)
    except BaseException:
        entry.holders -= 1
        if entry.holders == 0 and entry.session is not None and entry.expiry is None:
            _park(entry)
        raise


class _Unpooled:
    """A lease on a session no other run shares: releasing it closes it."""

    def __init__(self, session):
        self.session = session

    async def release(self, *, abort=False):
        await self.session.close()


async def _revoke(entry):
    entry.detach()
    if entry.opening is not None:
        opening, entry.opening = entry.opening, None
        opening.cancel()
        await asyncio.gather(opening, return_exceptions=True)
    if entry.session is not None:
        entry.session.failed = True
        await entry.session.close()


def _revoke_on_owner(entry):
    entry.loop.call_soon_threadsafe(lambda: spawn(_revoke(entry), name="mcp_chat_close"))


async def close_chat(chat_id=None):
    """Revoke every session of a chat (or all); holders' next calls fail as closed.

    Sessions of this event loop are closed before it returns; another live loop's
    sessions are closed by that loop."""
    for entry in [e for k, e in list(_entries.items()) if chat_id is None or k[1] == chat_id]:
        if entry.loop.is_closed():
            entry.detach()
        elif entry.loop is asyncio.get_running_loop():
            await _revoke(entry)
        else:
            _revoke_on_owner(entry)


def invalidate_chat(chat_id):
    """Deletion can run on a sync API worker; dispatch teardown to the owning loop."""
    for entry in [e for k, e in list(_entries.items()) if k[1] == chat_id]:
        # Plain flag writes take effect at once; dict and task work stays on the owning loop.
        entry.retired = True
        if entry.session is not None:
            entry.session.failed = True
        if not entry.loop.is_closed():
            _revoke_on_owner(entry)
