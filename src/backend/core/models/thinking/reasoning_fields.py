"""模型思考在线路上放在哪里：项目代码只在这里认思考字段。

Chat Completions 把思考放在 message / delta 的一个字段上，厂商叫法不一。认得的字段名只
维护在 `_REASONING_FIELDS` 一处。回传历史时字段名必须是端点自己用的那个，由
:mod:`core.models.probing.reasoning_field` 在配置期探测一次，写进 ``extra_config.reasoning_field``；
请求路径上不再判断。

主对话模型的流式 / 非流式解析沿用 AgentScope ``OpenAIChatModel`` 自带的解析器，
锁定版本同样两个字段都读（``tests/llm/test_reasoning_fields.py`` 钉住）。

Responses 把思考做成独立的条目（类型名取自 OpenAI SDK 的声明），正文在 ``content`` 与
``summary`` 的 ``text`` 里；``encrypted_content`` 是交还上游的，不算正文。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, get_args

from agentscope.message import ThinkingBlock
from openai.types.responses import ResponseReasoningItem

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


def is_responses_reasoning_item(item: Any) -> bool:
    """Responses 输出里的一项是不是思考条目（dict 或 SDK 对象）。"""
    kind = item.get("type") if isinstance(item, dict) else getattr(item, "type", None)
    return kind == _RESPONSES_REASONING_TYPE


def responses_reasoning_text(items: Iterable[Mapping[str, Any]]) -> str:
    """思考条目里模型自己的正文（不含加密串：那是交还上游的，不是给人看的）。"""
    return "\n".join(
        str(part["text"])
        for item in items
        for key in ("content", "summary")
        for part in item.get(key) or []
        if isinstance(part, dict) and part.get("text")
    )


def responses_output_text(payload: Mapping[str, Any]) -> str:
    """Responses 回复里给人看的正文（各 ``output_text`` 块依次相连）。"""
    return "".join(
        str(block.get("text") or "")
        for item in payload.get("output") or []
        if isinstance(item, dict)
        for block in item.get("content") or []
        if isinstance(block, dict) and block.get("type") == "output_text"
    )
