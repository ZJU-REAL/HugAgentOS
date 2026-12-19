"""ChatModel implementations + constructors for non-OpenAI-compat vendors."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, AsyncGenerator, Optional

import httpx
from agentscope.credential import (
    AnthropicCredential, DashScopeCredential, GeminiCredential, OllamaCredential, OpenAICredential,
)
from agentscope.formatter import (
    AnthropicChatFormatter, DashScopeChatFormatter, GeminiChatFormatter, OllamaChatFormatter, OpenAIChatFormatter,
)
from agentscope.message import Msg
from agentscope.model import (
    AnthropicChatModel, ChatResponse, DashScopeChatModel, GeminiChatModel, OllamaChatModel, OpenAIChatModel,
)
from agentscope.tool._types import ToolChoice
from core.models.providers._image_tokens import ImageTokenCountingMixin
from core.models.providers.registry import ProviderSpec
from core.models.reasoning_replay import ReasoningReplayMixin
from core.models.tool_call_identity import ToolCallIdentityMixin
from core.models.tool_result_media import NoDiskToolMediaMixin

logger = logging.getLogger(__name__)

_WIRE_PROTOCOLS = {
    "NativeAnthropicChatModel": "anthropic_messages",
    "NativeGeminiChatModel": "gemini_generate",
    "NativeDashScopeChatModel": "dashscope_generation",
    "NativeOllamaChatModel": "ollama_chat",
}
_BEDROCK_CRED_KEYS = (
    ("aws_region", "aws_region_name"),
    ("aws_access_key_id", "aws_access_key_id"),
    ("aws_secret_access_key", "aws_secret_access_key"),
)


class ReplayAnthropicFormatter(ReasoningReplayMixin, AnthropicChatFormatter):
    pass


class ReplayGeminiFormatter(ReasoningReplayMixin, NoDiskToolMediaMixin, GeminiChatFormatter):
    pass


class ReplayDashScopeFormatter(ReasoningReplayMixin, NoDiskToolMediaMixin, DashScopeChatFormatter):
    pass


class ReplayOllamaFormatter(ReasoningReplayMixin, NoDiskToolMediaMixin, OllamaChatFormatter):
    pass


class ReplayOpenAIFormatter(ReasoningReplayMixin, NoDiskToolMediaMixin, OpenAIChatFormatter):
    pass


def _with_provider(model_instance, provider_id: str, timeout: float):  # noqa: ANN001, ANN202
    model_instance._request_timeout = float(timeout)
    model_instance.provider_id = provider_id
    model_instance.wire_protocol = _WIRE_PROTOCOLS[type(model_instance).__name__]
    model_instance.formatter.replay_provider = provider_id
    model_instance.formatter.replay_model = model_instance.model
    model_instance.formatter.replay_protocol = model_instance.wire_protocol
    return model_instance


class NativeRequestTimeout:
    """Bound initial response and each subsequent stream read in the owning task."""

    _request_timeout: float = 600.0

    async def _call_api(self, *args, **kwargs):
        async with asyncio.timeout(self._request_timeout):
            response = await super()._call_api(*args, **kwargs)
        if not hasattr(response, "__aiter__"):
            return response

        async def stream():
            iterator = response.__aiter__()
            try:
                while True:
                    try:
                        async with asyncio.timeout(self._request_timeout):
                            yield await anext(iterator)
                    except StopAsyncIteration:
                        break
            finally:
                if (close := getattr(iterator, "aclose", None)) is not None:
                    await close()

        return stream()


class NativeAnthropicChatModel(NativeRequestTimeout, ToolCallIdentityMixin, ImageTokenCountingMixin, AnthropicChatModel):
    pass


class NativeGeminiChatModel(NativeRequestTimeout, ToolCallIdentityMixin, ImageTokenCountingMixin, GeminiChatModel):
    pass


class NativeDashScopeChatModel(NativeRequestTimeout, ToolCallIdentityMixin, ImageTokenCountingMixin, DashScopeChatModel):
    pass


class NativeOllamaChatModel(NativeRequestTimeout, ToolCallIdentityMixin, ImageTokenCountingMixin, OllamaChatModel):
    pass


# (model_cls, cred_cls, fmt_cls, default_model, accepts_base_url, uses_host, accepts_temperature)
_NATIVE_SPECS = {
    "AnthropicChatModel": (NativeAnthropicChatModel, AnthropicCredential, ReplayAnthropicFormatter, "claude-3-5-sonnet-latest", True, False, False),
    "GeminiChatModel": (NativeGeminiChatModel, GeminiCredential, ReplayGeminiFormatter, "gemini-1.5-pro", False, False, True),
    "DashScopeChatModel": (NativeDashScopeChatModel, DashScopeCredential, ReplayDashScopeFormatter, "qwen-max", True, False, True),
    "OllamaChatModel": (NativeOllamaChatModel, OllamaCredential, ReplayOllamaFormatter, "llama3", False, True, True),
}


def build_native_model(
    spec: ProviderSpec,
    *,
    model: str,
    temperature: float,
    max_tokens: Optional[int],
    base_url: str,
    api_key: str,
    context_size: int,
    stream: bool,
    timeout: float = 600,
):
    """Construct the corresponding native vendor model per spec.native_class."""
    entry = _NATIVE_SPECS.get(spec.native_class)
    if entry is None:
        raise ValueError(f"未支持的原生厂商类：{spec.native_class}")
    model_cls, cred_cls, fmt_cls, default_model, accepts_base_url, uses_host, accepts_temp = entry
    if uses_host:
        credential = cred_cls(host=base_url or "http://localhost:11434")
    else:
        cred_kw: dict[str, Any] = {"api_key": api_key or "DUMMY"}
        if accepts_base_url and base_url:
            cred_kw["base_url"] = base_url
        credential = cred_cls(**cred_kw)
    param_kw: dict[str, Any] = {"max_tokens": max_tokens}
    if accepts_temp:
        param_kw["temperature"] = temperature
    return _with_provider(
        model_cls(
            credential=credential,
            model=model or default_model,
            parameters=model_cls.Parameters(**param_kw),
            stream=stream,
            formatter=fmt_cls(),
            context_size=context_size,
        ),
        spec.id,
        timeout,
    )


class LiteLLMChatModel(NativeRequestTimeout, ToolCallIdentityMixin, ImageTokenCountingMixin, OpenAIChatModel):
    """Call any vendor via litellm, reusing OpenAIChatModel's OpenAI-format parser."""

    def __init__(
        self,
        *,
        litellm_model: str,
        litellm_kwargs: dict,
        model: str,
        parameters: "OpenAIChatModel.Parameters",
        stream: bool,
        timeout: float,
        context_size: int,
        http_client: httpx.AsyncClient,
        provider_id: str = "litellm",
    ) -> None:
        resolved_model = model or "litellm-model"
        super().__init__(
            credential=OpenAICredential(api_key="litellm", base_url="https://litellm.invalid"),
            model=resolved_model,
            parameters=parameters,
            stream=stream,
            max_retries=0,
            context_size=context_size,
            formatter=ReplayOpenAIFormatter(
                replay_provider=provider_id, replay_model=resolved_model, replay_protocol="openai_chat",
            ),
            # Upstream builds an OpenAI client unconditionally; litellm never uses it, so
            # it is built over the shared transport instead of a new connection pool.
            client_kwargs={"http_client": http_client},
        )
        self._litellm_model = litellm_model
        self.provider_id = provider_id
        self.wire_protocol = "openai_chat"
        self._litellm_kwargs = litellm_kwargs or {}
        self._timeout = timeout

    async def _call_api(  # type: ignore[override]
        self,
        model_name: str,
        messages: list[Msg],
        tools: list[dict] | None = None,
        tool_choice: ToolChoice | None = None,
        **generate_kwargs: Any,
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        try:
            import litellm
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "该 provider 需要 litellm（请在 requirements 增加 litellm 后重建镜像）"
            ) from exc

        kwargs: dict[str, Any] = {
            "model": self._litellm_model,
            "messages": await self.formatter.format(messages),
            "stream": self.stream,
            "timeout": self._timeout,
            **self._litellm_kwargs,
        }
        for key in ("max_tokens", "temperature"):
            if (val := getattr(self.parameters, key)) is not None:
                kwargs[key] = val
        fmt_tools, fmt_tool_choice = self._format_tools(tools, tool_choice)
        if fmt_tools:
            kwargs["tools"] = fmt_tools
        if fmt_tool_choice is not None:
            kwargs["tool_choice"] = fmt_tool_choice
        if self.stream:
            kwargs["stream_options"] = {"include_usage": True}
        kwargs.update(generate_kwargs)

        start_datetime = datetime.now()
        response = await litellm.acompletion(**kwargs)
        if self.stream:
            return self._parse_stream_response(start_datetime, response)
        return self._parse_completion_response(start_datetime, response, "wav")


def build_litellm_model(
    spec: ProviderSpec,
    *,
    model: str,
    temperature: float,
    max_tokens: Optional[int],
    timeout: int,
    provider_extra: dict,
    context_size: int,
    stream: bool,
    http_client: httpx.AsyncClient,
) -> LiteLLMChatModel:
    litellm_kwargs: dict[str, Any] = (
        {dst: provider_extra[src] for src, dst in _BEDROCK_CRED_KEYS if provider_extra.get(src)}
        if spec.id == "bedrock"
        else {}
    )
    return LiteLLMChatModel(
        litellm_model=f"{spec.litellm_prefix}{model}",
        litellm_kwargs=litellm_kwargs,
        model=model,
        parameters=OpenAIChatModel.Parameters(temperature=temperature, max_tokens=max_tokens),
        stream=stream,
        timeout=float(timeout),
        context_size=context_size,
        http_client=http_client,
        provider_id=spec.id,
    )
