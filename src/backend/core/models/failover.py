"""Cross-provider failover for chat models before the first stream event."""

from __future__ import annotations

import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Callable, Optional

from agentscope.message import Msg
from agentscope.model import ChatModelBase, ChatResponse
from agentscope.tool._types import ToolChoice
from core.models.providers._image_tokens import ImageTokenCountingMixin
from core.models.tool_call_identity import ToolCallIdentityMixin

logger = logging.getLogger(__name__)

PROVIDER_COOLDOWN_SECONDS = 120.0


def mark_provider_down(provider_id: str) -> None:
    if provider_id:
        process_state().cooldown[provider_id] = time.monotonic() + PROVIDER_COOLDOWN_SECONDS


def provider_is_cooling(provider_id: str) -> bool:
    until = process_state().cooldown.get(provider_id)
    if until is None:
        return False
    if time.monotonic() >= until:
        process_state().cooldown.pop(provider_id, None)
        return False
    return True


def clear_cooldowns() -> None:
    process_state().cooldown.clear()


def provider_is_unusable(exc: BaseException) -> bool:
    """Whether *exc* blames the provider rather than the request (400/422 stay fatal)."""
    import openai

    if isinstance(exc, (openai.BadRequestError, openai.UnprocessableEntityError)):
        return False
    if isinstance(exc, (openai.APIStatusError, openai.APIConnectionError, openai.APITimeoutError)):
        return True
    return type(exc) is openai.APIError


def _block_type(block: Any) -> str:
    return str((block.get("type") if isinstance(block, dict) else getattr(block, "type", "")) or "")


def _tool_result_holds_data(block: Any) -> bool:
    output = block.get("output") if isinstance(block, dict) else getattr(block, "output", None)
    return isinstance(output, list) and any(_block_type(item) == "data" for item in output)


def carries_media(messages: list[Msg]) -> bool:
    """Whether *messages* carry media blocks (directly or inside tool results)."""
    for msg in messages or []:
        if not isinstance(content := getattr(msg, "content", None), list):
            continue
        for block in content:
            kind = _block_type(block)
            if kind == "data" or (kind == "tool_result" and _tool_result_holds_data(block)):
                return True
    return False


class FailoverChatModel(ToolCallIdentityMixin, ImageTokenCountingMixin, ChatModelBase):
    """Presents a candidate chain as one model, switching on an unusable provider."""

    def __init__(
        self,
        primary: ChatModelBase,
        fallback_specs: list[Any],
        builder: Callable[[Any], ChatModelBase],
    ) -> None:
        self._primary = primary
        self._active_candidate = ContextVar("failover_active_candidate", default=None)
        self._fallback_specs = list(fallback_specs)
        self._builder = builder
        self._built: dict[int, ChatModelBase] = {}
        self._candidate_listener = ContextVar("candidate_context_listener", default=None)
        self.max_retries = 0

    @property
    def _active(self) -> ChatModelBase:
        return self._active_candidate.get() or self._primary

    def _adopt(self, model: ChatModelBase) -> None:
        self._active_candidate.set(model)

    @property
    def model(self) -> str:  # type: ignore[override]
        return self._active.model

    @property
    def stream(self) -> bool:  # type: ignore[override]
        return self._active.stream

    @property
    def context_size(self) -> int:  # type: ignore[override]
        return self._active.context_size

    @property
    def credential(self) -> Any:  # type: ignore[override]
        return self._active.credential

    @property
    def parameters(self) -> Any:  # type: ignore[override]
        return self._active.parameters

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._active, name)

    def set_candidate_context_listener(self, listener: Any) -> None:
        self._candidate_listener.set(listener)

    def _candidate(self, index: int) -> Optional[ChatModelBase]:
        if index == 0:
            return self._primary
        if index in self._built:
            return self._built[index]
        try:
            model = self._builder(self._fallback_specs[index - 1])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[failover] candidate %d could not be built: %s", index, exc)
            return None
        self._built[index] = model
        return model

    def _order(self) -> list[int]:
        indices = list(range(len(self._fallback_specs) + 1))
        live = [i for i in indices if not provider_is_cooling(self._pid_at(i))]
        return live + [i for i in indices if i not in live]

    def _pid_at(self, index: int) -> str:
        target = self._primary if index == 0 else self._fallback_specs[index - 1]
        return str(getattr(target, "provider_id", "") or "")

    def _reads_media(self, index: int) -> bool:
        if index == 0:
            return True
        from core.models.vision import model_supports_vision

        return model_supports_vision(self._fallback_specs[index - 1])

    def _media_readers(self, order: list[int]) -> list[int]:
        readers = [i for i in order if self._reads_media(i)]
        if len(readers) < len(order):
            logger.info("[failover] request carries media; skipping %d text-only candidate(s)", len(order) - len(readers))
        return readers

    async def _call_api(
        self,
        model_name: str,
        messages: list[Msg],
        tools: list[dict] | None = None,
        tool_choice: ToolChoice | None = None,
        **kwargs: Any,
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        order = self._order()
        if carries_media(messages):
            order = self._media_readers(order)
        last_exc: Optional[BaseException] = None

        for position, index in enumerate(order):
            if (candidate := self._candidate(index)) is None:
                continue
            is_last = position == len(order) - 1
            listener = self._candidate_listener.get()
            candidate_messages = await listener(candidate, messages, tools) if listener is not None else messages
            self._adopt(candidate)
            try:
                result = await candidate._call_api(
                    candidate.model, candidate_messages, tools, tool_choice, **kwargs
                )
                if not isinstance(result, AsyncGenerator):
                    self._adopt(candidate)
                    return result
                try:
                    first = await result.__anext__()
                except StopAsyncIteration:
                    self._adopt(candidate)
                    return _replay([], result)
                self._adopt(candidate)
                return _replay([first], result)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if is_last or not provider_is_unusable(exc):
                    raise
                self._note_switch(candidate, exc)

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("failover chain produced no usable candidate")

    def _note_switch(self, failed: ChatModelBase, exc: BaseException) -> None:
        pid = str(getattr(failed, "provider_id", "") or "")
        mark_provider_down(pid)
        logger.warning("[failover] provider %s (%s) unusable (%s); trying next candidate", pid, failed.model, type(exc).__name__)


async def _replay(head: list[ChatResponse], rest: AsyncGenerator[ChatResponse, None]) -> AsyncGenerator[ChatResponse, None]:
    for item in head:
        yield item
    async for item in rest:
        yield item


def with_failover(
    primary: ChatModelBase,
    resolved: Any,
    *,
    mode: Optional[str] = None,
    parameter_overrides: Optional[dict[str, Any]] = None,
):
    """Wrap *primary* in its failover chain, or return it unchanged when alone."""
    from core.models.chat_models import build_model_for_mode
    from core.models.config import ModelConfigService

    try:
        chain = ModelConfigService.get_instance().resolve_failover_chain(resolved)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[failover] chain resolve failed: %s", exc)
        return primary

    fallbacks = [c for c in chain if not resolved or c.provider_id != resolved.provider_id]
    if parameter_overrides:
        from dataclasses import replace

        fallbacks = [replace(cfg, **parameter_overrides) for cfg in fallbacks]
    if not fallbacks:
        return primary
    return FailoverChatModel(
        primary, fallbacks, lambda cfg: build_model_for_mode(cfg, mode=mode, stream=primary.stream),
    )


@dataclass
class FailoverState:
    cooldown: dict[str, float] = field(default_factory=dict)


_STATE = FailoverState()


def process_state() -> FailoverState:
    return _STATE
