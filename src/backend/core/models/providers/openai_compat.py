"""OpenAI-compatible transport, schemas and reasoning formatter."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from time import monotonic as _monotonic
from time import perf_counter as _perf_counter
from typing import Any, AsyncGenerator

import httpx
from agentscope.credential import OpenAICredential
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import (
    DataBlock,
    HintBlock,
    Msg,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
)
from agentscope.model import ChatResponse, OpenAIChatModel
from agentscope.tool._types import ToolChoice
from core.foundation.harness.capability_errors import CapabilityError
from core.models.chat.admission import check_request_admission
from core.models.providers.image_tokens import ImageTokenCountingMixin
from core.models.providers.stream_retry import stream_with_bounded_retry
from core.models.thinking.reasoning_fields import chat_reasoning_echo
from core.models.chat.reasoning_replay import ReasoningReplayMixin
from core.models.chat.tool_call_identity import ToolCallIdentityMixin
from core.models.chat.tool_schemas import wire_tool_chars, wire_tools
from core.models.chat.tool_result_media import NoDiskToolMediaMixin
from core.models.thinking.thinking_off import with_prompt_switch
from core.models.usage import record_provider_failure

logger = logging.getLogger(__name__)


def _safe_exception_chain(exc: BaseException) -> list[dict[str, str]]:
    """Identify wrapped SDK failures without serializing messages or requests."""
    known_codes = {
        "capability_error",
        "package_missing",
        "name_conflict",
        "view_unavailable",
        "integrity_failed",
        "install_conflict",
        "cloud_unavailable",
        "permission_denied",
        "dependency_missing",
    }
    chain: list[dict[str, str]] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and len(chain) < 8 and id(current) not in seen:
        seen.add(id(current))
        kind = type(current)
        entry = {"type": f"{kind.__module__}.{kind.__qualname__}"}
        if isinstance(current, CapabilityError) and kind.code in known_codes:
            entry["code"] = kind.code
        chain.append(entry)
        current = current.__cause__ or current.__context__
    return chain


# While the marker file exists (docker exec <backend> touch /tmp/jx-wire-dump), each model
# call writes its exact request body to /tmp/jx-wire.json. A file rather than an env var so
# it can be flipped on a running container, to capture what a live slow conversation sends.
_WIRE_DUMP_MARKER = "/tmp/jx-wire-dump"
_WIRE_DUMP_PATH = "/tmp/jx-wire.json"


def _dump_wire_payload(kwargs: dict) -> None:
    """Write the outgoing request body to disk when the marker file exists."""
    try:
        if not os.path.exists(_WIRE_DUMP_MARKER):
            return
        with open(_WIRE_DUMP_PATH, "w") as handle:
            json.dump(
                {
                    "messages": kwargs.get("messages"),
                    "tools": kwargs.get("tools"),
                    "extra_body": kwargs.get("extra_body"),
                    "params": {
                        k: v
                        for k, v in kwargs.items()
                        if k not in ("messages", "tools", "extra_body")
                    },
                },
                handle,
                ensure_ascii=False,
            )
    except Exception:  # pragma: no cover - diagnostics must never break a run
        logger.debug("[wire] payload dump failed", exc_info=True)


def _reasoning_steps(msg: Msg) -> list[list[Any]]:
    """Split one Msg's blocks into the ReAct steps it accumulated.

    AgentScope extends the last assistant message in place on every step
    (``agent/_agent.py``), so one Msg can hold a whole think → call → result → … → answer
    loop. The parent formatter flushes an assistant row per step; splitting on the same
    boundaries lets each row carry the reasoning that produced *it*. Attaching the whole
    reasoning to every row would rewrite history (a call reasoned with later conclusions)
    and resend text the IR budgeted for once.

    The parent flushes when a tool result or hint arrives and something is pending, so a
    step ends exactly there. Thinking blocks never make a row pending on their own.
    """
    steps: list[list[Any]] = []
    current: list[Any] = []
    pending = False
    for block in msg.get_content_blocks():
        if isinstance(block, (ToolResultBlock, HintBlock)) and pending:
            steps.append(current)
            current = []
            pending = False
        current.append(block)
        if isinstance(block, (TextBlock, DataBlock, ToolCallBlock)):
            pending = True
    if current:
        steps.append(current)
    return steps or [[]]


class ReasoningEchoChatFormatter(ReasoningReplayMixin, NoDiskToolMediaMixin, OpenAIChatFormatter):
    """OpenAI wire format, except the model's own reasoning is handed back to it.

    ``OpenAIChatFormatter`` drops every ThinkingBlock: the OpenAI API has no field for
    reasoning in history. Thinking-mode endpoints such as DeepSeek V4 refuse with a 400 an
    assistant message without the ``reasoning_content`` it produced, which kills exactly the
    turns that called a tool: the answer is cut off the moment the tools finish.

    A step that did no thinking sends no field at all (as deepseek-harness does), so
    endpoints that never emit reasoning on this channel see a byte-identical request.

    The field is the one the endpoint itself uses, probed at configuration time into
    ``extra_config.reasoning_field`` (see :mod:`core.models.thinking.reasoning_fields`).
    """

    reasoning_field: str = ""

    async def format(self, msgs: list[Msg]) -> list[dict[str, Any]]:
        self.assert_list_of_msgs(msgs)
        msgs = self.prepare_replay(msgs)

        messages: list[dict[str, Any]] = []
        for msg in msgs:
            for step in _reasoning_steps(msg):
                rows = await super().format([msg.model_copy(update={"content": step})])
                echo = chat_reasoning_echo(step, self.reasoning_field)
                if echo:
                    for row in rows:
                        if row.get("role") == "assistant":
                            row.update(echo)
                messages.extend(rows)
        return messages


def _untyped_body(create):
    """``chat.completions.create`` with messages and tools sent as given.

    The SDK rebuilds typed parameters key by key on every call, on the event loop, which on
    a long turn costs more than serialising the request. Ours are plain JSON already, so
    they go through ``extra_body``, which the SDK merges into the same request body as is.
    """

    async def issue(*, messages, tools=None, extra_body=None, **params):
        body = {"messages": messages, **({"tools": tools} if tools else {}), **(extra_body or {})}
        return await create(messages=[], extra_body=body, **params)

    return issue


@dataclass(frozen=True)
class OpenAIWire:
    """How an OpenAI-compatible endpoint is reached and asked, on either of its protocols."""

    credential: OpenAICredential
    model: str
    stream: bool
    http_client: httpx.AsyncClient
    # Required, no default: the compaction trigger is trigger_ratio × context_size, and
    # silently inheriting the upstream 128000 default once made a real 256k model compact
    # at half its window. make_chat_model resolves the configured value.
    context_size: int
    provider_id: str = "openai_compatible"
    extra_body: dict[str, Any] = field(default_factory=dict)
    # Thinking is off and this endpoint only honours the "/no_think" prompt switch.
    thinking_off_prompt: bool = False

    def sdk_kwargs(self) -> dict[str, Any]:
        """Constructor arguments AgentScope's two OpenAI model classes share."""
        return {
            "credential": self.credential,
            "model": self.model,
            "stream": self.stream,
            "context_size": self.context_size,
            # The agent layer (ModelConfig.max_retries) owns retries exclusively; two layers
            # would multiply (worst case 24 attempts).
            "max_retries": 0,
            # Upstream builds ``self.client`` unconditionally; hand it the shared
            # transport so that client *is* the one requests go through.
            "client_kwargs": {"http_client": self.http_client},
        }

    def replay_kwargs(self, protocol: str) -> dict[str, str]:
        """The identity reasoning is replayed to: the same provider, model and protocol."""
        return {
            "replay_provider": self.provider_id,
            "replay_model": self.model,
            "replay_protocol": protocol,
        }


class OpenAICompatClientMixin:
    """Share request admission, usage accounting, and bounded stream retries."""

    def _bind_wire(self, wire: OpenAIWire) -> None:
        self._http_client = wire.http_client
        self.provider_id = wire.provider_id
        self._extra_body = wire.extra_body
        self._thinking_off_prompt = wire.thinking_off_prompt

    async def _issue_with_accounting(
        self,
        issue,
        kwargs: dict[str, Any],
        model_name: str,
        parse_completion,
        *,
        log_elapsed: bool = False,
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        start_datetime = datetime.now()
        usage_started = _monotonic()
        _dump_wire_payload(kwargs)
        try:
            request_time = _perf_counter()
            check_request_admission()
            response = await issue(**kwargs)
            if log_elapsed:
                logger.info("[wire] response headers in %.0fms", (_perf_counter() - request_time) * 1000)
        except Exception as exc:
            logger.warning("Model request failed: exception_chain=%s", _safe_exception_chain(exc))
            await record_provider_failure(
                self, model_name, exc, started=usage_started, provider=self.provider_id
            )
            raise

        if self.stream:
            return stream_with_bounded_retry(
                self,
                reissue=lambda: issue(**kwargs),
                parse=self._parse_stream_response,
                model_name=model_name,
                start_datetime=start_datetime,
                response=response,
                request_started=usage_started,
            )
        return parse_completion(start_datetime, response)


class OpenAICompatChatModel(
    OpenAICompatClientMixin, ToolCallIdentityMixin, ImageTokenCountingMixin, OpenAIChatModel
):
    """OpenAIChatModel subclass: injects a custom http_client + extra_body; optional Azure OpenAI client.

    The ``_call_api`` body is copied from the parent class (agentscope 2.0.0); sync it when
    upgrading upstream.
    """

    # Recorded on every model step so replay knows which wire format produced it.
    wire_protocol = "openai_chat"

    def __init__(
        self,
        wire: OpenAIWire,
        *,
        parameters: "OpenAIChatModel.Parameters",
        azure: dict | None = None,
        reasoning_field: str = "",
    ) -> None:
        super().__init__(
            parameters=parameters,
            formatter=ReasoningEchoChatFormatter(
                reasoning_field=reasoning_field, **wire.replay_kwargs(self.wire_protocol)
            ),
            **wire.sdk_kwargs(),
        )
        self._bind_wire(wire)
        self._azure = azure  # when {"api_version": ...} is non-empty, use AsyncAzureOpenAI

    def _build_client(self):
        import openai

        if not self._azure:
            return self.client
        # Built once per model instance, over the same shared httpx client.
        cached = getattr(self, "_openai_client", None)
        if cached is None:
            cached = self._openai_client = openai.AsyncAzureOpenAI(
                api_key=self.credential.api_key.get_secret_value(),
                azure_endpoint=self.credential.base_url,
                api_version=self._azure.get("api_version", ""),
                http_client=self._http_client,
            )
        return cached

    async def _call_api(  # type: ignore[override]
        self,
        model_name: str,
        messages: list[Msg],
        tools: list[dict] | None = None,
        tool_choice: ToolChoice | None = None,
        **generate_kwargs: Any,
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        client = self._build_client()

        formatted_messages = await self.formatter.format(messages)
        if self._thinking_off_prompt:
            formatted_messages = with_prompt_switch(formatted_messages)

        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": formatted_messages,
            "stream": self.stream,
        }
        for name in ("max_tokens", "temperature", "top_p"):
            if (value := getattr(self.parameters, name)) is not None:
                kwargs[name] = value

        # Azure OpenAI doesn't recognize these custom fields; skip them to avoid 4xx.
        if self._extra_body and not self._azure:
            override = generate_kwargs.pop("extra_body", None) or {}
            kwargs["extra_body"] = {**self._extra_body, **override}

        kwargs.update(generate_kwargs)

        fmt_tools, fmt_tool_choice = wire_tools(self, tools, tool_choice)
        if fmt_tools:
            kwargs["tools"] = fmt_tools
            if not self.parameters.parallel_tool_calls:
                kwargs["parallel_tool_calls"] = False
        if fmt_tool_choice is not None:
            kwargs["tool_choice"] = fmt_tool_choice
        if self.stream:
            kwargs["stream_options"] = {"include_usage": True}

        sent_tools = kwargs.get("tools") or []
        if logger.isEnabledFor(logging.INFO):
            logger.info(
                "[wire] OUT model=%s msgs=%d tools=%d tool_chars=%d",
                model_name,
                len(kwargs.get("messages") or []),
                len(sent_tools),
                wire_tool_chars(self, tools, tool_choice, sent_tools) if sent_tools else 0,
            )
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "[wire] OUT msg_chars=%d",
                    len(json.dumps(kwargs.get("messages") or [], ensure_ascii=False)),
                )
        audio_cfg = kwargs.get("audio")
        audio_fmt = audio_cfg.get("format", "wav") if isinstance(audio_cfg, dict) else "wav"
        return await self._issue_with_accounting(
            _untyped_body(client.chat.completions.create),
            kwargs,
            model_name,
            lambda started, raw: self._parse_completion_response(started, raw, audio_fmt),
            log_elapsed=True,
        )
