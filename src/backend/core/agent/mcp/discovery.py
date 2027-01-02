"""MCP discovery policy, including capability revision caching and chat session reuse."""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass

from core.agent.constants import MCP_MANIFEST_SOURCES
from core.agent.mcp import breaker, chat_sessions, lifetime
from core.agent.mcp.client import credential, is_http_cfg
from core.agent.mcp.lifetime import MCPResource, bind_tools
from core.agent.mcp.session import Session
from core.capabilities.constants import MCP_INVOCATION_HEADER
from core.foundation.db.revisions import capability_revision
from core.foundation.harness.constants import MCP_CHANGED
from core.foundation.harness.registry.cache_invalidation import cache_invalidators
from core.foundation.infra.hashing import stable_json_hash

logger = logging.getLogger(__name__)

_MAX_LISTINGS = 1024
_VOLATILE_HEADERS = frozenset({"x-chat-id", "x-conversation-id", MCP_INVOCATION_HEADER.lower()})


def _headers(cfg, exclude):
    return {
        str(k).lower(): str(v)
        for k, v in (cfg.get("headers") or {}).items()
        if str(k).lower() not in exclude
    }


def _personal(cfg) -> bool:
    return cfg.get("oauth_provider") is not None or bool(cfg.get("owner_user_id"))


def _fingerprint(name, cfg, *, exclude, user) -> str:
    # A process server is what it runs; a remote one where it is and what reaches it.
    return stable_json_hash(
        {
            "name": name,
            "transport": cfg.get("transport"),
            "url": cfg.get("url"),
            "command": cfg.get("command"),
            "args": cfg.get("args"),
            "env": cfg.get("env"),
            "cwd": cfg.get("cwd"),
            "headers": _headers(cfg, exclude),
            "credential": credential(cfg),
            "user": user or "",
        }
    )


def breaker_key(name, cfg, user) -> str:
    runtime = {str(h).lower() for h in cfg.get("runtime_header_names") or ()}
    return _fingerprint(
        name, cfg, exclude=_VOLATILE_HEADERS | runtime, user=user if _personal(cfg) else None
    )


def listing_key(name, cfg, user) -> str:
    return _fingerprint(name, cfg, exclude=_VOLATILE_HEADERS, user=user)


@dataclass(frozen=True)
class _Listing:
    fuse: str
    signature: str
    descriptors: tuple
    context: tuple
    instructions: str
    revision: str | None  # capability revision it was listed under


_lock = threading.Lock()
_UNREAD = object()
_listings: dict[str, _Listing] = {}


def _failed(name, fuse):
    """The server did not answer: cool it down and stop trusting what it listed."""
    breaker.record_failure(name, fuse)
    with _lock:
        for key in [k for k, listing in _listings.items() if listing.fuse == fuse]:
            del _listings[key]


def _cached(key, revision):
    with _lock:
        listing = _listings.get(key)
        if listing is not None and listing.revision != revision:
            del _listings[key]
            return None
        return listing


def _forget(key, listing):
    with _lock:
        if _listings.get(key) is listing:
            del _listings[key]


def _watch(session, key):
    """Drop the listing cached under ``key`` once ``session`` hears that it changed."""
    with _lock:
        listing = _listings.get(key)
    session.on_lists_changed = lambda: _forget(key, listing)


def _remember(key, fuse, revision, session):
    # Copies, in and out: tool wrappers keep descriptor schemas, and runs must not share them.
    listing = _Listing(
        fuse,
        session.signature,
        tuple(d.model_copy(deep=True) for d in session.descriptors),
        tuple((kind, item.model_copy(deep=True)) for kind, item in session.context),
        session.instructions,
        revision,
    )
    with _lock:
        _listings.pop(key, None)
        _listings[key] = listing
        while len(_listings) > _MAX_LISTINGS:
            del _listings[next(iter(_listings))]
    _watch(session, key)


def _deferred(name, cfg, listing, interactions, *, key, fuse, revision, scope):
    session = Session.deferred(
        name,
        cfg,
        descriptors=[d.model_copy(deep=True) for d in listing.descriptors],
        context=[(kind, item.model_copy(deep=True)) for kind, item in listing.context],
        instructions=listing.instructions,
        signature=listing.signature,
    )
    resource = MCPResource(name, session=session, interactions=interactions)

    def unreachable(_exc):
        _failed(name, fuse)

    def connected(live):
        # A changed live listing replaces the cached one; the chat keeps the connection.
        if live.surface_changed:
            try:
                _remember(key, fuse, revision, live)
            except Exception:  # noqa: BLE001 - a listing that cannot be cached is still usable
                logger.warning("MCP listing for %s not cached", name, exc_info=True)
        else:
            _watch(live, key)
        if scope and not resource.closed:
            resource._lease = chat_sessions.adopt(scope, name, cfg, live)

    session.on_connect_failure = unreachable
    session.on_connected = connected
    resource.tools = bind_tools(resource, cfg)
    return resource


def _governed(cfg) -> bool:
    # Connection-owned client tools must fail loudly and manifests need no connection.
    return (
        not cfg.get("client_session_lease") and cfg.get("schema_source") not in MCP_MANIFEST_SOURCES
    )


def _assembly_cfg(cfg):
    seconds = breaker.seconds_from_env("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", 0)
    return (
        {**cfg, "discovery_timeout": seconds}
        if seconds > 0 and cfg.get("discovery_timeout") is None
        else cfg
    )


async def discover_for_run(
    name, cfg, *, user=None, interactions=None, scope=None, revision=_UNREAD
):
    """Bind one server for a run, skipping it while it cools down after a failure.

    ``scope`` (trusted user, chat, capability scope) lets the run share the chat's
    session. ``revision`` is the capability revision, read once by a caller binding
    several servers (read here when omitted). Raises ``breaker.ServerSkipped`` without
    touching the network while the breaker is open; any other exception is a
    discovery failure, which opens the breaker.
    """
    if not _governed(cfg):
        # A client-lease STDIO server stays in the chat's process pool (state and caps);
        # a client-lease HTTP session stays run-owned, as do manifests.
        return await lifetime.discover(
            name, cfg, interactions=interactions, scope=None if is_http_cfg(cfg) else scope
        )
    cfg = _assembly_cfg(cfg)
    fuse = breaker_key(name, cfg, user)
    breaker.admit(fuse)
    key = listing_key(name, cfg, user)
    if revision is _UNREAD:
        revision = await asyncio.to_thread(capability_revision.current_revision)
    listing = _cached(key, revision)
    if listing is not None:
        breaker.retry_abandoned(fuse)
    if scope:
        # Without a current listing the chat's session is not trusted either: it is
        # retired, and the server is listed afresh below.
        resource = await lifetime.reuse(
            name,
            cfg,
            scope=scope,
            interactions=interactions,
            signature=listing.signature if listing is not None else None,
        )
        if resource is not None:
            return resource
        if listing is not None:
            # The chat's session may have found the listing out of date and dropped it.
            listing = _cached(key, revision)
    if listing is not None and (not scope or is_http_cfg(cfg)):
        return _deferred(
            name, cfg, listing, interactions, key=key, fuse=fuse, revision=revision, scope=scope
        )
    try:
        resource = await lifetime.discover(name, cfg, interactions=interactions, scope=scope)
    except BaseException as exc:
        if isinstance(exc, Exception) and not isinstance(exc, chat_sessions.CapacityReached):
            _failed(name, fuse)
        else:
            # Cancellation or a full process pool says nothing about the server.
            breaker.retry_abandoned(fuse)
        raise
    breaker.record_success(name)
    if resource.session is not None:
        try:
            _remember(key, fuse, revision, resource.session)
        except Exception:  # noqa: BLE001 - a listing that cannot be cached is still usable
            logger.warning("MCP listing for %s not cached", name, exc_info=True)
    return resource


def reset():
    breaker.reset()
    with _lock:
        _listings.clear()


cache_invalidators().register(MCP_CHANGED, "mcp_discovery", reset)
