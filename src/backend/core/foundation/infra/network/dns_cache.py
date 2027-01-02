"""Keep a slow desktop resolver off the critical path of every message.

The local execution plane opens a fresh connection to the cloud for practically
every message: the gateway's nginx closes idle keep-alive connections after 65
seconds, less than a person takes to type the next question. Reconnecting costs
about 40 ms, but resolving the host is not always cheap on a user's own machine:
on a laptop running a VPN resolver alongside several interface resolvers, one
lookup was consistently measured at 11.0 seconds, paid once per message — more
than the model, the payload and the whole agent assembly combined.

Where the operating system caches lookups, as it should, this costs nothing.
Only successful answers are cached, and only for ``ttl_s``, so a proxy restart
or a network change is picked up at the next expiry.

Deliberately not installed on a cloud deployment: there the resolver is a
datacenter cache answering in microseconds, and masking a resolution change
would be a liability. ``core.foundation.config.local_mode`` owns that decision.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

DEFAULT_TTL_S = 300.0
MAX_ENTRIES = 256
_ttl_s = DEFAULT_TTL_S
_lock = threading.Lock()
_cache: Dict[Tuple[Any, ...], Tuple[float, Any]] = {}
_original: Optional[Callable[..., Any]] = None  # the resolver replaced by ``install``


def _store(key: Tuple[Any, ...], answer: Any, now: float) -> None:
    with _lock:
        if len(_cache) >= MAX_ENTRIES:
            for stale in [k for k, (expires, _) in _cache.items() if expires <= now]:
                del _cache[stale]
            if len(_cache) >= MAX_ENTRIES:
                _cache.clear()
        _cache[key] = (now + _ttl_s, answer)


def _cached_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    key = (host, port, family, type, proto, flags)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit is not None and hit[0] > now:
            return hit[1]
    # A failure is never cached: the exception propagates from here, so a name
    # that starts resolving is picked up on the very next attempt.
    answer = _original(host, port, family, type, proto, flags)
    _store(key, answer, now)
    return answer


def install(ttl_s: Optional[float] = None) -> bool:
    """Install the cache process-wide. Idempotent; True the first time it takes."""
    global _ttl_s, _original

    configured = os.getenv("HUGAGENT_DNS_CACHE_TTL_S")
    _ttl_s = float(configured) if configured else float(DEFAULT_TTL_S if ttl_s is None else ttl_s)
    if _ttl_s <= 0 or _original is not None:
        return False
    _original = socket.getaddrinfo
    socket.getaddrinfo = _cached_getaddrinfo
    return True


def uninstall() -> None:
    global _original

    clear()
    if _original is not None:
        socket.getaddrinfo = _original
        _original = None


def clear() -> None:
    with _lock:
        _cache.clear()


def installed() -> bool:
    return _original is not None
