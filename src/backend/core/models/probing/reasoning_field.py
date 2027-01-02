"""配置期探测：一个 Chat Completions 端点把思考放在哪个字段上。"""

from __future__ import annotations

import json
import logging
from typing import Optional

import httpx
from core.models.http_clients import bearer_headers
from core.models.probing.target import ProbeTarget
from core.models.providers.registry import get_spec, wants_responses
from core.models.thinking.reasoning_fields import chat_reasoning
from core.models.thinking.thinking_off import template_kwargs_on

logger = logging.getLogger(__name__)

_TIMEOUT_S = 15


async def _first_reasoning_field(response: httpx.Response) -> str:
    """读到第一帧思考就返回它的字段名；先出现正文或工具调用、或读完都没有时为空串。"""
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if field := chat_reasoning(delta)[0]:
                return field
            if delta.get("content") or delta.get("tool_calls"):
                return ""
    return ""


async def probe_chat_reasoning_field(target: ProbeTarget) -> Optional[str]:
    """配置期探一次：这个端点把思考放在哪个字段上。

    用运行时默认的思考开关（与模型工厂同一个构造函数）发一句话，流式读到第一帧思考就
    断开，返回它的字段名。
    先出现正文或工具调用说明端点在这个开关下不思考，返回空串（也是结论，不必再探）。
    请求失败、凭据被拒等无结论时返回 ``None``，调用方什么都不写。从不抛出。
    """
    if not (target.base_url or "").strip():
        return None
    url = f"{target.base_url.rstrip('/')}/chat/completions"
    payload = {
        "model": target.model_name,
        "messages": [{"role": "user", "content": "1+1=?"}],
        "max_tokens": 64,
        "stream": True,
        "chat_template_kwargs": template_kwargs_on(None),
    }
    headers = bearer_headers(target.api_key)
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code == 200:
                    return await _first_reasoning_field(response)
                logger.info(
                    "[models] reasoning field probe %s -> HTTP %s", url, response.status_code
                )
    except Exception as exc:  # noqa: BLE001 - reported, never fatal
        logger.info(
            "[models] reasoning field probe %s failed: %s: %s", url, type(exc).__name__, exc
        )
    return None


async def autofill_reasoning_field(target: ProbeTarget) -> bool:
    """给走 ``/chat/completions`` 的对话端点记下思考字段，写进 ``target.extra``；写了返回 True。

    保存模型与启动补齐共用这一条规则：已记录的不重探（端点变了由调用方先清掉），
    走 Responses 或非 OpenAI 引擎的不探，探不出结论的不写。
    """
    if "reasoning_field" in target.extra:
        return False
    spec = get_spec(target.provider)
    if spec.engine != "openai" or wants_responses(spec, target.extra.get("api_protocol")):
        return False
    field = await probe_chat_reasoning_field(target)
    if field is None:
        return False
    target.extra["reasoning_field"] = field
    logger.info("[models] reasoning field detected for %s: %r", target.model_name, field)
    return True
