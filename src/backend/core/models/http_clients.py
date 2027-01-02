"""HTTP plumbing shared by every call to a model endpoint: headers and connection pools."""

from __future__ import annotations

import os
import threading
from typing import Any, Awaitable, Callable, Optional, TypeVar

import httpx
import requests
from core.foundation.config.local_mode import install_local_network_tuning
from core.foundation.harness.registry.host_identity import state_fingerprint
from core.foundation.harness.registry.model_credentials import is_reference, request_hook
from core.foundation.infra.concurrency.loop_local import loop_local
from core.models.constants import MODEL_TIMEOUT_SECONDS

_T = TypeVar("_T")

# Enough idle sockets for concurrent runs (main agent + subagents + memory extraction all
# talk to the same gateway) without pinning connections open forever.
_POOL_LIMITS = httpx.Limits(
    max_connections=int(os.getenv("LLM_HTTP_MAX_CONNECTIONS", "100")),
    max_keepalive_connections=int(os.getenv("LLM_HTTP_MAX_KEEPALIVE", "40")),
    keepalive_expiry=float(os.getenv("LLM_HTTP_KEEPALIVE_EXPIRY_S", "300")),
)


def bearer_headers(api_key: str) -> dict[str, str]:
    """JSON request headers; an endpoint without a key gets no ``Authorization`` at all."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


async def _close_all(clients: dict[Any, httpx.AsyncClient]) -> None:
    for client in list(clients.values()):
        await client.aclose()


# One pool per event loop and credential identity. A model instance is built fresh on every
# chat turn; a client per instance meant a TCP handshake to the gateway on every turn's
# critical path (measured ~0.7-1.4s through a local TUN proxy) and, as it was never closed,
# sockets that grew monotonically.
_loop_clients = loop_local(dict, close=_close_all)


def loop_clients() -> dict[Any, httpx.AsyncClient]:
    """The running loop's pooled clients by credential identity."""
    return _loop_clients.get()


def pooled_client(api_key: str = "", base_url: str = "") -> httpx.AsyncClient:
    """The running loop's shared client for model endpoints.

    A desktop capability reference in ``api_key`` gets a client of its own that resolves the
    reference on every request; any other key is the caller's to send. Without a running loop
    (synchronous construction in scripts and tests) the client is not kept.
    """
    # The gateway culls idle connections well inside a person's typing pause, so the next
    # message re-resolves: the largest cost of the turn on a device with a slow resolver.
    # No-op unless this process is the desktop local backend.
    install_local_network_tuning()

    hooks: dict[str, list] = {}
    identity: tuple = ()
    if is_reference(api_key):
        hook, captured = request_hook(api_key, base_url)
        identity = (api_key, base_url, state_fingerprint(captured))
        hooks = {"request": [hook]}
    try:
        clients = loop_clients()
    except RuntimeError:
        clients = {}
    client = clients.get(identity)
    if client is None or client.is_closed:
        client = clients[identity] = httpx.AsyncClient(
            timeout=httpx.Timeout(MODEL_TIMEOUT_SECONDS), limits=_POOL_LIMITS, event_hooks=hooks
        )
    return client


async def send_again_if_dropped(send: Callable[[], Awaitable[_T]]) -> _T:
    """``send()``, once more when the connection broke.

    A kept connection can be closed by the server just as it is reused; that says nothing
    about the request.
    """
    try:
        return await send()
    except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError):
        return await send()


async def post_once(
    url: str, *, headers: dict[str, str], json: dict[str, Any], timeout: float
) -> httpx.Response:
    """POST over the shared pool for a call that has no retry of its own."""
    client = pooled_client()
    return await send_again_if_dropped(
        lambda: client.post(url, headers=headers, json=json, timeout=timeout)
    )


_SESSION: Optional[requests.Session] = None
_SESSION_LOCK = threading.Lock()


def http_session() -> requests.Session:
    """One pooled blocking session per process, for the embedding and reranker endpoints."""
    global _SESSION
    if _SESSION is None:
        with _SESSION_LOCK:
            if _SESSION is None:
                _SESSION = requests.Session()
    return _SESSION
