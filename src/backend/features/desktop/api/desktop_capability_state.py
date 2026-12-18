"""Shared state of the desktop capability gateway routes: lazy upstream HTTP client, bearer scheme and the runtime headers a tool call may forward."""
from __future__ import annotations
from typing import Optional
import httpx
from fastapi.security import HTTPBearer


gateway_client: Optional[httpx.AsyncClient] = None


bearer = HTTPBearer(auto_error=False)


RUNTIME_CONTEXT_HEADERS = {
    "x-chat-id",
    "x-channel-id",
    "x-conversation-id",
    "x-allowed-dataset-ids",
    "x-reranker-enabled",
}
