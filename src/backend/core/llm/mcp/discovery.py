"""Discovery policy for a run's HTTP MCP servers: failure memory and a short listing cache.

Every agent assembly (each turn, sub-agent and plan step) binds its servers anew.
Without memory, a server that accepts connections but never answers costs every
assembly a full discovery timeout, and a healthy one costs a handshake plus four
listings it usually never uses.

- A failed discovery opens a breaker for that server (per user when the server
  carries user credentials). Until its cooldown ends, assemblies skip the server at
  once and say so; after it one assembly tries again, and another failure doubles
  the cooldown. Any working connection to the server closes the breaker, whoever
  opened it (an assembly, a deferred call, an admin probe, a plugin activation).
- A successful discovery is kept for a short TTL under the server's configuration
  fingerprint and the user. A run that hits it gets the same tools from a deferred
  session, which connects on the first call. If the live tool list changed, the
  cached listing is dropped and each tool checks its own definition (RemoteTool).
- Changing any MCP configuration (``refresh_mcp_caches``) forgets both.

State is per process and shared by every event loop in it (sub-agent threads run
their own), so all access holds one lock and never awaits under it. Admin probes and
mid-run plugin activation call ``lifetime.discover`` directly: they always reach the
live server and are never skipped.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass

from core.infra.hashing import stable_json_hash
from core.llm.constants import MCP_INVOCATION_HEADER, MCP_MANIFEST_SOURCES
from core.llm.mcp import lifetime
from core.llm.mcp.client import is_http_cfg
from core.llm.mcp.invocation import audience_for
from core.llm.mcp.lifetime import MCPResource, bind_tools
from core.llm.mcp.session import Session, tool_signature

logger = logging.getLogger(__name__)

_FIRST_PARTY_LISTING_TTL = 60.0  # built-in servers change their tools only on deploy
_DEFAULT_LISTING_TTL = 30.0
_DEFAULT_COOLDOWN = 30.0
_MAX_COOLDOWN = 300.0
_MAX_ENTRIES = 1024
# Per-call values that never change what a server lists or whether it is reachable.
_VOLATILE_HEADERS = frozenset({"x-chat-id", "x-conversation-id", MCP_INVOCATION_HEADER.lower()})


class ServerSkipped(RuntimeError):
    """Discovery was not attempted: the server failed recently and is cooling down."""

    def __init__(self, retry_in):
        # retry_in: seconds until the next attempt, None while another run is retrying.
        self.retry = (f"将在 {max(1, round(retry_in))} 秒后重试" if retry_in is not None
                      else "其他会话正在重试")
        super().__init__("近期连接失败，暂时跳过，" + self.retry)


def _seconds(env, default):
    try:
        value = float(os.getenv(env, ""))
    except ValueError:
        return default
    return value if value >= 0 else default


def _credential(cfg):
    """Which OAuth credential the server is reached with, never the secret itself."""
    provider = cfg.get("oauth_provider")
    if provider is None:
        return None
    storage = getattr(getattr(provider, "context", None), "storage", None)
    tokens = (getattr(storage, "bundle", None) or {}).get("tokens")
    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        # No recognizable token: this provider is its own identity, so nothing is shared.
        return f"provider:{id(provider)}"
    return {"storage": type(storage).__name__, "user": getattr(storage, "user_id", None),
            "token": stable_json_hash(tokens["access_token"])}


def _headers(cfg, exclude):
    return {str(k).lower(): str(v) for k, v in (cfg.get("headers") or {}).items()
            if str(k).lower() not in exclude}


def _personal(cfg) -> bool:
    return cfg.get("oauth_provider") is not None or bool(cfg.get("owner_user_id"))


def _fingerprint(name, cfg, *, exclude, user) -> str:
    return stable_json_hash({"name": name, "transport": cfg.get("transport"), "url": cfg.get("url"),
                             "headers": _headers(cfg, exclude), "credential": _credential(cfg),
                             "user": user or ""})


def breaker_key(name, cfg, user) -> str:
    """A server's reachability: its configuration and credentials, not the run's context
    headers. A user-credentialed server fails for that user alone."""
    runtime = {str(h).lower() for h in cfg.get("runtime_header_names") or ()}
    return _fingerprint(name, cfg, exclude=_VOLATILE_HEADERS | runtime,
                        user=user if _personal(cfg) else None)


def listing_key(name, cfg, user) -> str:
    """What a server lists: every header that reaches it except per-call ones, its
    credential, and always the user, so no listing crosses users."""
    return _fingerprint(name, cfg, exclude=_VOLATILE_HEADERS, user=user)


@dataclass
class _Failure:
    name: str
    until: float
    streak: int
    retrying: bool = False


@dataclass(frozen=True)
class _Listing:
    fuse: str
    signature: str  # tool_signature(descriptors), computed once per listing
    descriptors: tuple
    context: tuple
    instructions: str
    expires: float


_lock = threading.Lock()
_failures: dict[str, _Failure] = {}
_listings: dict[str, _Listing] = {}


def _prune(now):
    """Drop expired listings and long-settled failures (caller holds the lock)."""
    for key in [k for k, listing in _listings.items() if listing.expires <= now]:
        del _listings[key]
    # A failure past its cooldown still carries the streak for the next attempt;
    # one idle for a full maximum cooldown beyond that is forgotten.
    for key in [k for k, f in _failures.items() if not f.retrying and f.until + _MAX_COOLDOWN <= now]:
        del _failures[key]
    for entries in (_listings, _failures):
        while len(entries) > _MAX_ENTRIES:
            del entries[next(iter(entries))]


def _admit(fuse):
    """Raise ServerSkipped while the server cools down; admit one retry after it."""
    with _lock:
        failure = _failures.get(fuse)
        if failure is None:
            return
        remaining = failure.until - time.monotonic()
        if remaining > 0:
            raise ServerSkipped(remaining)
        if failure.retrying:
            raise ServerSkipped(None)
        failure.retrying = True


def _failed(name, fuse):
    with _lock:
        previous = _failures.get(fuse)
        streak = previous.streak + 1 if previous else 1
        cooldown = min(_seconds("MCP_DISCOVERY_COOLDOWN_SECONDS", _DEFAULT_COOLDOWN) * 2 ** (streak - 1),
                       _MAX_COOLDOWN)
        _failures.pop(fuse, None)  # re-insert at the end, so the size cap drops the oldest first
        _failures[fuse] = _Failure(name, time.monotonic() + cooldown, streak)
        for key in [k for k, listing in _listings.items() if listing.fuse == fuse]:
            del _listings[key]
        _prune(time.monotonic())


def _retry_abandoned(fuse):
    with _lock:
        failure = _failures.get(fuse)
        if failure is not None:
            failure.retrying = False


def record_success(name):
    """A working connection to ``name`` ends its cooldown for every user."""
    with _lock:
        for key in [k for k, failure in _failures.items() if failure.name == name]:
            del _failures[key]


def _forget_listing(key):
    with _lock:
        _listings.pop(key, None)


def _cached(key):
    with _lock:
        _prune(time.monotonic())
        return _listings.get(key)


def _ttl(cfg):
    if audience_for(cfg["url"]):
        return _FIRST_PARTY_LISTING_TTL
    return _seconds("MCP_LISTING_CACHE_TTL_SECONDS", _DEFAULT_LISTING_TTL)


def _remember(key, fuse, cfg, session):
    ttl = _ttl(cfg)
    if ttl <= 0:
        return
    # Copies, in and out: tool wrappers keep descriptor schemas, and runs must not share them.
    listing = _Listing(fuse, tool_signature(session.descriptors),
                       tuple(d.model_copy(deep=True) for d in session.descriptors),
                       tuple((kind, item.model_copy(deep=True)) for kind, item in session.context),
                       session.instructions, time.monotonic() + ttl)
    with _lock:
        _listings.pop(key, None)  # re-insert at the end, so the size cap drops the oldest first
        _listings[key] = listing
        _prune(time.monotonic())


def _deferred(name, cfg, listing, interactions, key, fuse):
    session = Session.deferred(
        name, cfg,
        descriptors=[d.model_copy(deep=True) for d in listing.descriptors],
        context=[(kind, item.model_copy(deep=True)) for kind, item in listing.context],
        instructions=listing.instructions, signature=listing.signature)

    def unreachable(_exc):
        _failed(name, fuse)

    # Rediscovery happened on connect; the next assembly lists the server afresh.
    session.on_connect_failure = unreachable
    session.on_surface_changed = lambda: _forget_listing(key)
    resource = MCPResource(name, session=session, interactions=interactions)
    resource.tools = bind_tools(resource, cfg)
    return resource


def _governed(cfg) -> bool:
    # Connection-owned client tools must fail loudly, manifests need no connection,
    # and chat-scoped STDIO sessions are already pooled.
    return (is_http_cfg(cfg) and not cfg.get("client_session_lease")
            and cfg.get("schema_source") not in MCP_MANIFEST_SOURCES)


def _assembly_cfg(cfg):
    """Assembly may wait less than probes and activations; unset keeps the 30 s default."""
    seconds = _seconds("MCP_ASSEMBLY_DISCOVERY_TIMEOUT_SECONDS", 0)
    if seconds > 0 and cfg.get("discovery_timeout") is None:
        return {**cfg, "discovery_timeout": seconds}
    return cfg


async def discover_for_run(name, cfg, *, user=None, interactions=None, scope=None):
    """Bind one server for a run, skipping it while it cools down after a failure.

    Raises ``ServerSkipped`` without touching the network while the breaker is open;
    any other exception is a discovery failure, which opens the breaker.
    """
    if not _governed(cfg):
        return await lifetime.discover(name, cfg, interactions=interactions, scope=scope)
    cfg = _assembly_cfg(cfg)
    fuse = breaker_key(name, cfg, user)
    _admit(fuse)
    key = listing_key(name, cfg, user)
    listing = _cached(key)
    if listing is not None:
        _retry_abandoned(fuse)
        return _deferred(name, cfg, listing, interactions, key, fuse)
    try:
        resource = await lifetime.discover(name, cfg, interactions=interactions, scope=scope)
    except BaseException as exc:
        if isinstance(exc, Exception):
            _failed(name, fuse)
        else:
            # Cancellation says nothing about the server: let the next run retry.
            _retry_abandoned(fuse)
        raise
    record_success(name)
    if resource.session is not None:
        try:
            _remember(key, fuse, cfg, resource.session)
        except Exception:  # noqa: BLE001 - a listing that cannot be cached is still usable
            logger.warning("MCP listing for %s not cached", name, exc_info=True)
    return resource


def reset():
    """Forget every failure and listing: MCP configuration changed (refresh_mcp_caches)."""
    with _lock:
        _failures.clear()
        _listings.clear()
