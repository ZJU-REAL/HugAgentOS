"""Repair missing or duplicate tool_call IDs at the model-response boundary."""

from __future__ import annotations

import logging
from typing import Any, AsyncGenerator, List
from uuid import uuid4

from agentscope.model import ChatResponse

logger = logging.getLogger(__name__)


def _field(block: Any, name: str) -> str:
    value = block.get(name) if isinstance(block, dict) else getattr(block, name, None)
    return value if isinstance(value, str) else ""


def _set_id(block: Any, value: str) -> None:
    if isinstance(block, dict):
        block["id"] = value
    else:
        block.id = value


def _tool_calls(response: Any) -> List[Any]:
    return [
        b for b in (getattr(response, "content", None) or []) if _field(b, "type") == "tool_call"
    ]


class ToolCallIdentity:
    """Per-call repairer for blank or duplicated tool_call IDs."""

    def __init__(self, label: str) -> None:
        self._label = label
        self._token = uuid4().hex[:8]
        self._synthetic: dict[tuple[str, int], str] = {}

    def apply(self, response: Any) -> None:
        seen: dict[str, int] = {}
        blank: dict[str, int] = {}
        for block in _tool_calls(response):
            name, call_id = _field(block, "name"), _field(block, "id")
            if not call_id:
                ordinal = blank.get(name, 0)
                blank[name] = ordinal + 1
                call_id = self._synthesize(name, ordinal)
                _set_id(block, call_id)
            repeats = seen.get(call_id, 0)
            seen[call_id] = repeats + 1
            if repeats:
                unique = f"{call_id}-jx{repeats + 1}"
                logger.warning(
                    "%s reused tool call id %r inside one response; this call is now %r",
                    self._label,
                    call_id,
                    unique,
                )
                _set_id(block, unique)
                seen[unique] = seen.get(unique, 0) + 1

    def _synthesize(self, name: str, ordinal: int) -> str:
        key = (name, ordinal)
        if (call_id := self._synthetic.get(key)) is None:
            call_id = f"jx-{self._token}-{len(self._synthetic)}"
            self._synthetic[key] = call_id
            logger.warning(
                "%s returned a tool call without an id (%s); it is now %r",
                self._label,
                name or "<unnamed>",
                call_id,
            )
        return call_id


async def _repaired(
    stream: AsyncGenerator[ChatResponse, None], identity: ToolCallIdentity
) -> AsyncGenerator[ChatResponse, None]:
    async for chunk in stream:
        identity.apply(chunk)
        yield chunk


class ToolCallIdentityMixin:
    """Repair tool-call ids on every response the model produces."""

    async def __call__(self, *args: Any, **kwargs: Any):  # type: ignore[override]
        result = await super().__call__(*args, **kwargs)  # type: ignore[misc]
        identity = ToolCallIdentity(
            f"{getattr(self, 'provider_id', '') or type(self).__name__}/{getattr(self, 'model', '')}"
        )
        if isinstance(result, ChatResponse):
            identity.apply(result)
            return result
        return _repaired(result, identity)
