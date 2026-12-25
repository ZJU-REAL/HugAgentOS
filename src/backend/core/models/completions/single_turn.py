"""Single-turn text completions over either Chat Completions or Responses API."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

import httpx

from core.models.constants import PROTOCOL_RESPONSES

_TEXT_ITEM = "output_text"


@dataclass(frozen=True)
class Endpoint:
    base_url: str
    api_key: str
    model_name: str
    provider: str = "openai_compatible"
    api_protocol: Optional[str] = None
    # 模型行的 id：首次使用时探明的关思考方式写回这一行；环境变量配置的端点没有行。
    provider_id: str = ""
    # 记录在案的关思考方式；None 表示还没探明。
    thinking_off: Optional[str] = None

    @classmethod
    def from_resolved(cls, cfg: Any) -> "Endpoint":
        """由 ``ModelConfigService.resolve()`` 的结果构造。"""
        from core.models.thinking_off import stored_control

        extra = getattr(cfg, "extra", None) or {}
        return cls(
            base_url=cfg.base_url,
            api_key=cfg.api_key,
            model_name=cfg.model_name,
            provider=getattr(cfg, "provider", "") or "openai_compatible",
            api_protocol=extra.get("api_protocol"),
            provider_id=getattr(cfg, "provider_id", "") or "",
            thinking_off=stored_control(extra),
        )

    @property
    def thinking_off_key(self) -> str:
        from core.models.thinking_off import fingerprint

        return fingerprint(self.base_url, self.model_name, self.provider, self.api_protocol)

    @property
    def speaks_responses(self) -> bool:
        from core.models.chat_models import wants_responses
        from core.models.providers.registry import get_spec

        return wants_responses(get_spec(self.provider), self.api_protocol)


@dataclass(frozen=True)
class Completion:
    text: str
    usage: dict[str, int]


class SingleTurnError(RuntimeError):
    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"{status} {body[:200]}")
        self.status = status
        self.body = body


def turns(prompt: str, system: Optional[str] = None) -> list[dict[str, str]]:
    head = [{"role": "system", "content": system}] if system else []
    return [*head, {"role": "user", "content": prompt}]


def build_request(
    endpoint: Endpoint,
    messages: Sequence[Mapping[str, Any]],
    *,
    temperature: float,
    max_tokens: Optional[int] = None,
    thinking_off: Optional[str] = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Build ``(url, headers, json_body)`` matching the endpoint's wire protocol."""
    from core.harness.registry.model_credentials import prepare_request_headers
    from core.models.thinking_off import apply_to_body, control_or_unsettled

    responses = endpoint.speaks_responses
    # 还没探明时照旧：Chat 线发模板开关，Responses 线什么都不发。
    control = thinking_off or control_or_unsettled(
        endpoint.thinking_off, endpoint.thinking_off_key, legacy_switch=not responses
    )
    base = endpoint.base_url.rstrip("/")
    headers = prepare_request_headers(endpoint.api_key, endpoint.base_url)
    if not endpoint.api_key:
        # 免鉴权的自建端点：空凭据拼出的 "Bearer " 是非法请求头，httpx 直接拒发。
        headers.pop("Authorization", None)

    if responses:
        body: dict[str, Any] = {
            "model": endpoint.model_name,
            "input": [_responses_item(m) for m in messages],
            "stream": False,
            "store": False,
            "temperature": temperature,
        }
        if max_tokens is not None:
            body["max_output_tokens"] = max_tokens
        apply_to_body(body, control, responses=True)
        return f"{base}/{PROTOCOL_RESPONSES}", headers, body

    body = {
        "model": endpoint.model_name,
        "messages": [dict(m) for m in messages],
        "stream": False,
        "temperature": temperature,
    }
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    # 辅助调用只要结论，思考纯属浪费 token 和时延。
    apply_to_body(body, control, responses=False)
    return f"{base}/chat/completions", headers, body


def _responses_item(message: Mapping[str, Any]) -> dict[str, Any]:
    role = str(message.get("role") or "user")
    block = _TEXT_ITEM if role == "assistant" else "input_text"
    return {"type": "message", "role": role, "content": [{"type": block, "text": str(message.get("content") or "")}]}


def parse_response(endpoint: Endpoint, payload: dict[str, Any]) -> Completion:
    if endpoint.speaks_responses:
        text = _responses_text(payload)
    else:
        choices = payload.get("choices") or [{}]
        text = str((choices[0].get("message") or {}).get("content") or "")
    return Completion(text=text.strip(), usage=_usage(payload.get("usage")))


def _responses_text(payload: dict[str, Any]) -> str:
    return "".join(
        str(block.get("text") or "")
        for item in (payload.get("output") or []) if isinstance(item, dict)
        for block in (item.get("content") or []) if isinstance(block, dict) and block.get("type") == _TEXT_ITEM
    )


def _usage(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    cached = (raw.get("prompt_tokens_details") or raw.get("input_tokens_details") or {}).get("cached_tokens")
    return {
        "prompt_tokens": int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0),
        "completion_tokens": int(raw.get("completion_tokens") or raw.get("output_tokens") or 0),
        "cache_read_tokens": int(raw.get("cache_read_tokens") or cached or 0),
        "cache_write_tokens": int(raw.get("cache_write_tokens") or 0),
    }


async def complete(
    endpoint: Endpoint, prompt: str, *, system: Optional[str] = None,
    temperature: float, max_tokens: Optional[int] = None, timeout: float = 30.0,
) -> Completion:
    from core.models.thinking_off import settle_endpoint

    endpoint = await settle_endpoint(endpoint, wait_s=timeout)
    url, headers, body = build_request(
        endpoint, turns(prompt, system), temperature=temperature, max_tokens=max_tokens
    )
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, headers=headers, json=body)
    if resp.status_code != 200:
        raise SingleTurnError(resp.status_code, resp.text)
    return parse_response(endpoint, resp.json())
