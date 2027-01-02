"""Clients of the models memory uses, and one-shot calls to the memory model."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Mapping, Optional
from weakref import WeakKeyDictionary

from core.foundation.config.settings import settings
from core.foundation.harness.registry.host_identity import state_fingerprint
from core.foundation.harness.registry.model_credentials import (
    bind,
    is_reference,
    request_hook,
    sync_client_kwargs,
)
from core.foundation.infra.text.json_output import json_object_spans
from core.models.completions.endpoint import Endpoint
from core.models.config import ModelConfigService
from core.models.probing.thinking_off import settle_endpoint
from core.models.thinking.reasoning_fields import chat_reasoning_text
from core.models.thinking.thinking_off import model_thinks

logger = logging.getLogger(__name__)

_REASONING_HEADROOM_TOKENS = 3000


def resolve_memory_model():
    """The memory role's endpoint, as a single-turn ``Endpoint``, plus its ``extra_config``.

    Priority: the DB `memory` role config (via ModelConfigService) → env fallback (no row,
    so no probed facts: ``extra`` is empty).
    Consistent with ``core.memory.vector.client._build_mem0_config``.
    """

    try:
        mem_cfg = ModelConfigService.get_instance().resolve("memory")
        if mem_cfg and mem_cfg.base_url and mem_cfg.api_key:
            return Endpoint.from_resolved(mem_cfg), dict(mem_cfg.extra or {})
    except Exception as exc:
        logger.debug("[extractor] DB memory config unavailable: %s", exc)
    cfg = settings.memory
    endpoint = Endpoint(
        base_url=cfg.model_url or "", api_key=cfg.api_key or "", model_name=cfg.model_name or ""
    )
    return endpoint, {}


def openai_client(entry: dict, *, timeout: Optional[float] = None, max_retries: int = 0):
    """A blocking client for a mem0 ``llm`` / ``embedder`` entry; credential references resolve
    per request."""
    from openai import OpenAI

    kw = sync_client_kwargs(
        entry["api_key"],
        entry["openai_base_url"],
        **({"timeout": timeout} if timeout is not None else {}),
    )
    if timeout is not None:
        kw["timeout"] = timeout
    return OpenAI(
        api_key=entry["api_key"], base_url=entry["openai_base_url"], max_retries=max_retries, **kw
    )


def _client_identity(base_url: str, api_key: str) -> tuple:
    """桌面网关引用绑定账号：桥接身份变了就要换客户端（凭据轮换不换）。"""

    if not is_reference(api_key):
        return (base_url, api_key)

    return (base_url, api_key, state_fingerprint(bind(api_key, base_url)))


@dataclass(frozen=True)
class _Thinking:
    """What the memory model's probed facts say about its thinking.

    ``thinks`` is None when nothing has been probed (env-configured endpoint, or a probe
    that could not reach it); ``field`` is the probed ``reasoning_field``, None when absent.
    """

    thinks: Optional[bool]
    field: Optional[str]


async def _memory_thinking(endpoint, extra: dict, wait_s: float) -> _Thinking:
    """Read the probed facts; settle the thinking-off control once when it is missing.

    The first-use probe gets at most ``wait_s`` (the caller's own budget); past that it
    finishes in the background and this call proceeds as if nothing were probed.
    """

    endpoint = await settle_endpoint(endpoint, wait_s=wait_s)
    field = extra.get("reasoning_field")
    return _Thinking(
        thinks=model_thinks(extra, endpoint.thinking_off),
        field=field if isinstance(field, str) else None,
    )


async def _get_client(settle_wait_s: float) -> tuple[object, str, "_Thinking"]:
    """A dedicated memory LLM client, not shared with the main conversation.

    Returns ``(client, model_name, thinking facts)``.
    """
    endpoint, extra = resolve_memory_model()
    base_url, api_key, model_name = endpoint.base_url, endpoint.api_key, endpoint.model_name
    if not base_url or not api_key or not model_name:
        raise RuntimeError(
            f"memory LLM config incomplete: base_url={bool(base_url)} "
            f"api_key={bool(api_key)} model_name={bool(model_name)}"
        )
    thinking = await _memory_thinking(endpoint, extra, settle_wait_s)
    identity = _client_identity(base_url, api_key)
    clients = process_state().clients
    loop = asyncio.get_running_loop()
    # No await between the lookup and the store, so one loop never builds two.
    held = clients.get(loop)
    if held is None or held.identity != identity:
        held = clients[loop] = _LoopClient(_build_client(base_url, api_key), identity)
        logger.info(
            "[extractor] memory LLM client initialized model=%s base=%s", model_name, base_url
        )
    return held.client, model_name, thinking


def _build_client(base_url: str, api_key: str) -> Any:
    from openai import AsyncOpenAI

    http_client = None
    if is_reference(api_key):
        import httpx

        hook, _captured = request_hook(api_key, base_url)
        http_client = httpx.AsyncClient(timeout=180.0, event_hooks={"request": [hook]})
    return AsyncOpenAI(base_url=base_url, api_key=api_key, http_client=http_client, timeout=180.0)


async def close_loop_client() -> None:
    """Release the running loop's client; for loops that end before the process does."""
    held = process_state().clients.pop(asyncio.get_running_loop(), None)
    if held is not None:
        await held.client.close()


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        if len(lines) >= 2:
            text = "\n".join(lines[1:])
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def parse_json(raw: str, *, require_key: Optional[str] = None) -> Optional[dict]:
    """Fault-tolerant JSON parser returning the last valid dict containing ``require_key``."""
    if not raw:
        return None
    s = _strip_fences(raw)

    def _acceptable(value: Any) -> bool:
        return isinstance(value, dict) and (require_key is None or require_key in value)

    try:
        parsed = json.loads(s)
        if _acceptable(parsed):
            return parsed
    except json.JSONDecodeError:
        pass

    for candidate in reversed(json_object_spans(s)):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if _acceptable(parsed):
            return parsed

    logger.debug("[extractor] failed to parse JSON: %r", raw[:200])
    return None


# A reasoning model spends its budget narrating before it answers, so a budget
# sized for the answer alone is cut off before the JSON arrives, and that failure
# is invisible: every extractor returns None and nothing is written. The floor
# applies unless the probed facts say the memory model does not think (it is the
# safe side of not knowing).
def _token_budget(max_tokens: int, thinking: _Thinking) -> int:
    if thinking.thinks is False:
        return max_tokens
    return max(max_tokens, _REASONING_HEADROOM_TOKENS)


def _thinking_text(message: Any, field: Optional[str]) -> str:
    """Thinking on the probed field; with no probe on record, whichever field carries it."""

    if field is None:
        return chat_reasoning_text(message)
    if not field:
        return ""
    value = message.get(field) if isinstance(message, dict) else getattr(message, field, None)
    return value if isinstance(value, str) else ""


async def _ask(prompt: str, timeout_s: float, max_tokens: int) -> tuple[Any, _Thinking]:
    """The memory model's reply message to one prompt; raises when there is none."""
    client, model_name, thinking = await _get_client(timeout_s)
    resp = await asyncio.wait_for(
        client.chat.completions.create(
            model=model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=_token_budget(max_tokens, thinking),
        ),
        timeout=timeout_s,
    )
    return resp.choices[0].message, thinking


async def complete_text(prompt: str, *, timeout_s: float, max_tokens: int) -> str:
    """The memory model's answer, thinking left out; raises when the call fails."""
    message, _thinking = await _ask(prompt, timeout_s, max_tokens)
    return (getattr(message, "content", None) or "").strip()


async def run_llm_with_prompt(
    prompt: str,
    timeout_s: int,
    *,
    max_tokens: int = 800,
) -> Optional[str]:
    """The memory model's answer, or None when it is unavailable, too slow or empty."""
    try:
        message, thinking = await _ask(prompt, timeout_s, max_tokens)
    except asyncio.TimeoutError:
        logger.info("[extractor] LLM call timed out after %ds", timeout_s)
        return None
    except Exception as exc:
        logger.warning("[extractor] LLM call failed: %s", exc)
        return None
    # Some OpenAI-compatible reasoning endpoints put everything on the
    # reasoning field and leave `content` empty. The answer is in there.
    content = (getattr(message, "content", None) or "").strip()
    return content or _thinking_text(message, thinking.field).strip() or None


def fill_prompt(
    template: str,
    user_msg: str,
    assistant_msg: str,
    extra: Optional[dict[str, Any]] = None,
) -> str:
    """Fill the prompt template with conversation fields and current date."""
    payload = {
        "user_msg": user_msg,
        "assistant_msg": assistant_msg,
        "curr_date": date.today().isoformat(),
    }
    if extra:
        payload.update(extra)
    try:
        return template.format(**payload)
    except KeyError as exc:
        logger.warning("[extractor] prompt template missing key: %s", exc)
        return template


@dataclass(frozen=True)
class JsonExtractor:
    """A prompt over one turn whose answer is a JSON object with ``require_key``.

    Awaiting it gives that object, or None when the model gave no usable answer.
    """

    template: str
    max_tokens: int
    require_key: str
    require_list: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict)

    async def __call__(
        self, user_msg: str, assistant_msg: str, timeout_s: int, **extra: Any
    ) -> Optional[dict]:
        prompt = fill_prompt(self.template, user_msg, assistant_msg, extra={**self.extra, **extra})
        raw = await run_llm_with_prompt(prompt, timeout_s=timeout_s, max_tokens=self.max_tokens)
        parsed = parse_json(raw, require_key=self.require_key) if raw is not None else None
        if parsed is None or (self.require_list and not isinstance(parsed[self.require_key], list)):
            return None
        return parsed


@dataclass(frozen=True)
class _LoopClient:
    client: Any
    identity: tuple


@dataclass
class BaseState:
    # A client's connections belong to the event loop that opened them, and the evolution
    # cycle calls the memory model from its own short-lived loops.
    clients: WeakKeyDictionary[asyncio.AbstractEventLoop, _LoopClient] = field(
        default_factory=WeakKeyDictionary
    )


_STATE = BaseState()


def process_state() -> BaseState:
    return _STATE
