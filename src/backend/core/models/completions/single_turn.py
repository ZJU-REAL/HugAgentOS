"""Single-turn text completions over either Chat Completions or Responses API."""

from __future__ import annotations

from typing import Optional

from core.models.completions.endpoint import (
    Completion,
    Endpoint,
    build_request,
    parse_response,
    turns,
)
from core.models.http_clients import post_once
from core.models.probing.thinking_off import settle_endpoint


class SingleTurnError(RuntimeError):
    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"{status} {body[:200]}")
        self.status = status
        self.body = body


async def complete(
    endpoint: Endpoint,
    prompt: str,
    *,
    system: Optional[str] = None,
    temperature: float,
    max_tokens: Optional[int] = None,
    timeout: float = 30.0,
) -> Completion:
    endpoint = await settle_endpoint(endpoint, wait_s=timeout)
    url, headers, body = build_request(
        endpoint, turns(prompt, system), temperature=temperature, max_tokens=max_tokens
    )
    resp = await post_once(url, headers=headers, json=body, timeout=timeout)
    if resp.status_code != 200:
        raise SingleTurnError(resp.status_code, resp.text)
    return parse_response(endpoint, resp.json())
