"""Keep execd endpoint metadata and SDK HTTP transports on the same route."""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)
_SERVICES = ("_command_service", "_filesystem_service", "_health_service", "_metrics_service", "_isolated_service")


def repoint_execd_clients(sandbox: Any, endpoint: str) -> bool:
    """Switch all supported execd clients together, or leave the proxy intact."""
    changes: list[tuple[Any, str, Any, Any]] = []
    seen: set[tuple[int, str]] = set()

    def add(obj: Any, name: str, value: Any) -> None:
        key = (id(obj), name)
        if key not in seen:
            seen.add(key)
            changes.append((obj, name, getattr(obj, name), value))

    try:
        from opensandbox._httpx import build_async_redirect_event_hooks

        for name in _SERVICES:
            service = getattr(sandbox, name, None)
            if service is None:
                continue
            ep = getattr(service, "execd_endpoint", None)
            if ep is None or service.connection_config.protocol != "http":
                return False
            client = service._httpx_client
            generated = getattr(service, "_client", None)
            if not isinstance(client, httpx.AsyncClient):
                return False
            if generated is not None and generated.get_async_httpx_client() is not client:
                return False
            url = f"http://{endpoint}"
            add(ep, "endpoint", endpoint)
            add(client, "base_url", httpx.URL(url + "/"))
            # The SDK drops the access token from requests that leave the origin a client was
            # built for, so the new origin has to be told to every client of the service.
            for http in (client, getattr(service, "_sse_client", None)):
                if http is not None:
                    hooks = build_async_redirect_event_hooks(url, service.connection_config.event_hooks)
                    add(http, "event_hooks", hooks)
            if generated is not None:
                add(generated, "_base_url", url)
            elif name != "_isolated_service":
                return False
    except (AttributeError, ImportError):
        logger.warning("[opensandbox] unsupported SDK execd client layout; keeping proxy")
        return False
    if not changes:
        return False
    applied = []
    try:
        for obj, name, old, new in changes:
            setattr(obj, name, new)
            applied.append((obj, name, old))
    except Exception:
        for obj, name, old in reversed(applied):
            setattr(obj, name, old)
        logger.warning("[opensandbox] execd route update failed; restored proxy", exc_info=True)
        return False
    return True
