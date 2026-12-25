"""SDK-native connections; project authorization is attached at the transport boundary."""
import math
import os
from contextlib import asynccontextmanager
from typing import Any
import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client


HTTP_TRANSPORTS = frozenset({"streamable_http", "sse"})
_KB_SERVER_ID = "retrieve_dataset_content"


def _positive_timeout(value: Any, default: float) -> float:
    try:
        parsed = float(value)
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


def _execution_timeout(name: str, cfg: dict) -> float:
    """Resolve a hard tool-call deadline, with a tighter KB-specific default."""
    if cfg.get("execution_timeout") is not None:
        return _positive_timeout(cfg["execution_timeout"], 120.0)
    if name == _KB_SERVER_ID:
        return _positive_timeout(os.getenv("KB_MCP_EXECUTION_TIMEOUT_SECONDS"), 75.0)
    return _positive_timeout(os.getenv("MCP_TOOL_EXECUTION_TIMEOUT_SECONDS"), 120.0)


def _http_transport_timeout(name: str, cfg: dict, execution_timeout: float) -> float:
    if cfg.get("transport_timeout") is not None:
        return _positive_timeout(cfg["transport_timeout"], 30.0)
    if name == _KB_SERVER_ID:
        # Leave a small margin beyond the MCP server's own structured timeout
        # so callers receive its tool_result instead of a transport exception.
        return execution_timeout + 5.0
    if name == "internet_search":
        # Search returns per-query timeouts after its 45-second batch deadline.
        return 50.0
    return 30.0


def is_http_cfg(cfg: dict) -> bool:
    return cfg.get("transport") in HTTP_TRANSPORTS


def discovery_timeout(cfg: dict) -> float:
    """Handshake + listing deadline; agent assembly may set a shorter one per server
    (core.llm.mcp.discovery), probes a longer one."""
    return _positive_timeout(cfg.get("discovery_timeout"), 30.0)


def _signs_invocations(cfg) -> bool:
    from core.llm.constants import MCP_INVOCATION_HEADER
    return any(str(key).lower() == MCP_INVOCATION_HEADER.lower() for key in cfg.get("headers") or {})


def credential(cfg):
    """Which OAuth credential the server is reached with, never the secret itself."""
    from core.infra.hashing import stable_json_hash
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


def connection_config(cfg) -> dict:
    """``cfg`` as plain data that decides what a connection built from it sends.

    The OAuth provider becomes the credential it carries; the invocation proof is left
    out because ``authorized_transport`` signs every request afresh."""
    from core.llm.constants import MCP_INVOCATION_HEADER
    plain = {key: value for key, value in cfg.items() if key != "oauth_provider"}
    if cfg.get("headers"):
        plain["headers"] = {key: value for key, value in cfg["headers"].items()
                            if str(key).lower() != MCP_INVOCATION_HEADER.lower()}
    plain["credential"] = credential(cfg)
    return plain


@asynccontextmanager
async def authorized_transport(name, cfg):
    from core.llm.mcp.invocation import audience_for, issue
    from core.llm.constants import MCP_PLUGIN_HEADER
    provider = cfg.get("oauth_provider")
    headers = cfg.get("headers") or {}
    # A built-in server's audience is fixed by its URL: resolve it once, sign each request.
    audience = audience_for(cfg["url"]) if _signs_invocations(cfg) else None

    async def authorize(request):
        from core.llm.mcp.callbacks import CURRENT_CALL
        call = CURRENT_CALL.get()
        if call is not None and call.budget is not None:
            # This request is bounded by the invocation execution budget. HTTP
            # read time includes human waits; retain connect/write/pool limits.
            request.extensions["timeout"] = {**request.extensions.get("timeout", {}), "read": None}
        if provider is not None:
            await provider.mcp_request_hook(request)
        if audience:
            try:
                request.headers.update(issue(
                    audience, request.headers.get("x-current-user-id") or "",
                    request.headers.get("x-chat-id") or "", request.headers.get(MCP_PLUGIN_HEADER, ""),
                ))
            except ValueError:
                pass  # signing is not configured: the server refuses the call itself

    timeout = _http_transport_timeout(name, cfg, _execution_timeout(name, cfg))
    if cfg["transport"] == "sse":
        def factory(headers=None, timeout=None, auth=None):
            return httpx2.AsyncClient(headers=headers, timeout=timeout, auth=auth,
                                      event_hooks={"request": [authorize]})
        # One SSE stream serves all invocations; a shared idle deadline cannot
        # distinguish human waits. Discovery and invocation budgets bound work.
        async with sse_client(cfg["url"], headers=headers, timeout=timeout,
                              sse_read_timeout=math.inf, auth=provider, httpx_client_factory=factory) as streams:
            yield streams
    else:
        async with create_mcp_http_client(headers=headers, timeout=httpx2.Timeout(timeout),
                                          auth=provider) as http:
            http.event_hooks["request"].append(authorize)
            async with streamable_http_client(cfg["url"], http_client=http) as streams:
                yield streams


class ToolSchemaChanged(ValueError):
    """A tool listed by a frozen client differs from the one the run was authorized on."""


class AuthorizedClient(Client):
    """Reject schema changes within a frozen run instead of replaying an old permission."""
    def freeze(self, descriptors):
        self.frozen_tools = {d.name: d.model_dump(mode="json") for d in descriptors}

    async def list_tools(self, **kwargs):
        page = await super().list_tools(**kwargs)
        frozen = getattr(self, "frozen_tools", None)
        if frozen is not None:
            for tool in page.tools:
                if frozen.get(tool.name) != tool.model_dump(mode="json"):
                    raise ToolSchemaChanged("MCP tool schema changed; a new authorized run is required")
        return page


def make_client(name: str, cfg: dict, *, sampling_callback=None, elicitation_callback=None,
                message_handler=None) -> Client:
    """One native client per authorized lifetime; negotiation belongs to the SDK.

    Cross-run listing reuse lives in core.llm.mcp.discovery, which can verify a reused
    listing against the live server before any call; an SDK response cache cannot."""
    transport = (authorized_transport(name, cfg) if is_http_cfg(cfg) else
                 StdioServerParameters(command=cfg.get("command", "python"),
                                       args=cfg.get("args", []), env=cfg.get("env") or None,
                                       cwd=cfg.get("cwd")))
    # Interactive sessions also serve resources/prompts, whose SDK methods expose
    # no per-request timeout. Session.open bounds discovery, and SessionTool
    # bounds each invocation; never mutate a shared SDK timer during a callback.
    sdk_timeout = math.inf if elicitation_callback is not None else _execution_timeout(name, cfg)
    return AuthorizedClient(transport, mode="auto", read_timeout_seconds=sdk_timeout,
                            sampling_callback=sampling_callback, elicitation_callback=elicitation_callback,
                            message_handler=message_handler)
