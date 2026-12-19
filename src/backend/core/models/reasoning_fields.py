"""模型思考在线路上放在哪里：项目代码只在这里认思考字段。

Chat Completions 把思考放在 message / delta 的一个字段上，厂商叫法不一。认得的字段名只
维护在 `_REASONING_FIELDS` 一处，读取（主对话之外的网关翻译、记忆抽取、配置期探测）
都按它认。回传历史时字段名必须是端点自己用的那个——这是端点的事实，由
:func:`probe_chat_reasoning_field` 在配置期探测一次，写进 ``extra_config.reasoning_field``，
模型加载时带上；请求路径上不再判断。

主对话模型的流式 / 非流式解析沿用 AgentScope ``OpenAIChatModel`` 自带的解析器，
锁定版本同样两个字段都读（``tests/llm/test_reasoning_fields.py`` 钉住）。

Responses 把思考做成独立的条目（类型名取自 OpenAI SDK 的声明），正文在 ``content`` 与
``summary`` 的 ``text`` 里；``encrypted_content`` 是交还上游的，不算正文。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Iterable, Mapping, Optional, get_args

import httpx
from agentscope.message import ThinkingBlock
from openai.types.responses import ResponseReasoningItem

logger = logging.getLogger(__name__)

# 各厂商放思考的字段名，按优先级排；新厂商换了叫法只改这里。
# 第一项也是端点还没探测出字段时回传用的名字。
_REASONING_FIELDS = ("reasoning_content", "reasoning")

# Responses 协议的思考条目类型，从 SDK 的类型声明里读，不自己写。
_RESPONSES_REASONING_TYPE = get_args(ResponseReasoningItem.model_fields["type"].annotation)[0]


def chat_reasoning(obj: Any) -> tuple[str, str]:
    """一条 message 或一帧 delta 上的思考：``(字段名, 正文)``，没有时 ``("", "")``。

    dict 与 SDK 对象都收；几个字段同时有正文时按 `_REASONING_FIELDS` 的顺序取。
    """
    is_dict = isinstance(obj, dict)
    for field in _REASONING_FIELDS:
        value = obj.get(field) if is_dict else getattr(obj, field, None)
        if value and isinstance(value, str):
            return field, value
    return "", ""


def chat_reasoning_text(obj: Any) -> str:
    """一条 message 或一帧 delta 上的思考正文，没有时为空串。"""
    return chat_reasoning(obj)[1]


def chat_reasoning_echo(blocks: Iterable[Any], field: str) -> dict[str, str]:
    """一步助手输出要交还上游的思考：``{field: 正文}``，没有思考时为空 dict。

    ``field`` 是端点探测出的字段；还没探测出（空串）时用 `_REASONING_FIELDS` 第一项。
    """
    reasoning = "\n".join(
        block.thinking for block in blocks if isinstance(block, ThinkingBlock) and block.thinking
    )
    return {field or _REASONING_FIELDS[0]: reasoning} if reasoning else {}


async def probe_chat_reasoning_field(
    *,
    base_url: str,
    api_key: str,
    model_name: str,
    timeout: int = 15,
) -> Optional[str]:
    """配置期探一次：这个端点把思考放在哪个字段上。

    用运行时默认的思考开关（与模型工厂同一个构造函数）发一句话，流式读到第一帧思考就
    断开，返回它的字段名。
    先出现正文或工具调用说明端点在这个开关下不思考，返回空串（也是结论，不必再探）。
    请求失败、凭据被拒等无结论时返回 ``None``，调用方什么都不写。从不抛出。
    """
    from core.models.providers.openai_compat import _build_chat_template_kwargs

    if not (base_url or "").strip():
        return None
    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": "1+1=?"}],
        "max_tokens": 64,
        "stream": True,
        "chat_template_kwargs": _build_chat_template_kwargs(reasoning_effort=None),
    }
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code != 200:
                    logger.info(
                        "[models] reasoning field probe %s -> HTTP %s", url, response.status_code
                    )
                    return None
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
                        field = chat_reasoning(delta)[0]
                        if field:
                            return field
                        if delta.get("content") or delta.get("tool_calls"):
                            return ""
    except Exception as exc:  # noqa: BLE001 - reported, never fatal
        logger.info(
            "[models] reasoning field probe %s failed: %s: %s", url, type(exc).__name__, exc
        )
        return None
    return ""


async def autofill_reasoning_field(
    *, provider: str, base_url: str, api_key: str, model_name: str, extra: dict
) -> bool:
    """给走 ``/chat/completions`` 的对话端点记下思考字段，写进 *extra*；写了返回 True。

    保存模型与启动补齐共用这一条规则：已记录的不重探（端点变了由调用方先清掉），
    走 Responses 或非 OpenAI 引擎的不探，探不出结论的不写。
    """
    from core.models.chat_models import wants_responses
    from core.models.providers.registry import get_spec

    if "reasoning_field" in extra:
        return False
    spec = get_spec(provider)
    if spec.engine != "openai" or wants_responses(spec, extra.get("api_protocol")):
        return False
    field = await probe_chat_reasoning_field(
        base_url=base_url, api_key=api_key, model_name=model_name
    )
    if field is None:
        return False
    extra["reasoning_field"] = field
    logger.info("[models] reasoning field detected for %s: %r", model_name, field)
    return True


def is_responses_reasoning_item(item: Any) -> bool:
    """Responses 输出里的一项是不是思考条目（dict 或 SDK 对象）。"""
    kind = item.get("type") if isinstance(item, dict) else getattr(item, "type", None)
    return kind == _RESPONSES_REASONING_TYPE


def responses_reasoning_text(items: Iterable[Mapping[str, Any]]) -> str:
    """思考条目里模型自己的正文（不含加密串：那是交还上游的，不是给人看的）。"""
    parts: list[str] = []
    for item in items:
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("text"):
                parts.append(str(part["text"]))
        for part in item.get("summary") or []:
            if isinstance(part, dict) and part.get("text"):
                parts.append(str(part["text"]))
    return "\n".join(parts)
