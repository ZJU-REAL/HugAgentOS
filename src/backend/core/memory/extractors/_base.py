"""Extractor base: shared LLM invocation, JSON parsing, timeout protection."""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Optional

from core.config.settings import settings
from core.infra.json_output import json_object_spans as _json_candidates

logger = logging.getLogger(__name__)

_REASONING_HEADROOM_TOKENS = 3000


def _resolve_memory_model():
    """The memory role's endpoint, as a single-turn ``Endpoint``, plus its ``extra_config``.

    Priority: the DB `memory` role config (via ModelConfigService) → env fallback (no row,
    so no probed facts: ``extra`` is empty).
    Consistent with `core/memory/service.py::_build_mem0_config`.
    """
    from core.models.completions.single_turn import Endpoint

    try:
        from core.models.config import ModelConfigService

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


def _resolve_memory_model_config() -> tuple[str, str, str]:
    """Returns (base_url, api_key, model_name)."""
    endpoint, _extra = _resolve_memory_model()
    return endpoint.base_url, endpoint.api_key, endpoint.model_name


def _client_identity(base_url: str, api_key: str) -> tuple:
    """桌面网关引用绑定账号：桥接身份变了就要换客户端（凭据轮换不换）。"""
    from core.harness.registry.model_credentials import bind, is_reference

    if not is_reference(api_key):
        return (base_url, api_key)
    from core.harness.registry.execution_identity import state_fingerprint as _state_fingerprint

    return (base_url, api_key, _state_fingerprint(bind(api_key, base_url)))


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
    from core.models.thinking_off import model_thinks, settle_endpoint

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
    endpoint, extra = _resolve_memory_model()
    base_url, api_key, model_name = endpoint.base_url, endpoint.api_key, endpoint.model_name
    if not base_url or not api_key or not model_name:
        raise RuntimeError(
            f"memory LLM config incomplete: base_url={bool(base_url)} "
            f"api_key={bool(api_key)} model_name={bool(model_name)}"
        )
    thinking = await _memory_thinking(endpoint, extra, settle_wait_s)
    identity = _client_identity(base_url, api_key)
    state = process_state()
    if state.client is not None and state.model_name is not None and state.client_identity_key == identity:
        return state.client, state.model_name, thinking
    async with state.client_lock:
        if state.client is not None and state.model_name is not None and state.client_identity_key == identity:
            return state.client, state.model_name, thinking
        from core.harness.registry.model_credentials import is_reference, request_hook
        from openai import AsyncOpenAI

        http_client = None
        if is_reference(api_key):
            import httpx

            hook, _captured = request_hook(api_key, base_url)
            http_client = httpx.AsyncClient(timeout=180.0, event_hooks={"request": [hook]})
        state.client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key,
            http_client=http_client,
            timeout=180.0,
        )
        state.model_name = model_name
        state.client_identity_key = identity
        logger.info("[extractor] memory LLM client initialized model=%s base=%s", model_name, base_url)
        return state.client, state.model_name, thinking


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

    for candidate in reversed(_json_candidates(s)):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if _acceptable(parsed):
            return parsed

    logger.debug("[extractor] failed to parse JSON: %r", raw[:200])
    return None


# A reasoning model spends its budget narrating before it answers. The
# extraction prompts need a few hundred tokens for the answer itself, so a
# budget sized for the answer alone gets consumed by the narration and the reply
# is cut off mid-thought — the JSON never arrives. That failure is invisible:
# every extractor returns None, nothing is written, and the product simply
# reports that no turn ever had anything worth remembering. This floor is what
# makes the memory pipeline work for a thinking model. It applies only when the
# probed facts say the memory model thinks, or when nothing has been probed yet
# (the floor is the safe side of not knowing).
def _token_budget(max_tokens: int, thinking: _Thinking) -> int:
    if thinking.thinks is False:
        return max_tokens
    return max(max_tokens, _REASONING_HEADROOM_TOKENS)


def _thinking_text(message: Any, field: Optional[str]) -> str:
    """Thinking on the probed field; with no probe on record, whichever field carries it."""
    from core.models.reasoning_fields import chat_reasoning_text

    if field is None:
        return chat_reasoning_text(message)
    if not field:
        return ""
    value = message.get(field) if isinstance(message, dict) else getattr(message, field, None)
    return value if isinstance(value, str) else ""


async def run_llm_with_prompt(
    prompt: str,
    timeout_s: int,
    *,
    max_tokens: int = 800,
) -> Optional[str]:
    """Call the dedicated memory LLM with timeout protection; return text or None."""
    try:
        client, model_name, thinking = await _get_client(timeout_s)
    except Exception as exc:
        logger.warning("[extractor] memory client unavailable: %s", exc)
        return None

    try:
        resp = await asyncio.wait_for(
            client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=_token_budget(max_tokens, thinking),
            ),
            timeout=timeout_s,
        )
        message = resp.choices[0].message
        content = (getattr(message, "content", None) or "").strip()
        if content:
            return content
        # Some OpenAI-compatible reasoning endpoints put everything on the
        # reasoning field and leave `content` empty. The answer is in there.
        return _thinking_text(message, thinking.field).strip() or None
    except asyncio.TimeoutError:
        logger.info("[extractor] LLM call timed out after %ds", timeout_s)
        return None
    except Exception as exc:
        logger.warning("[extractor] LLM call failed: %s", exc)
        return None


def fill_prompt(
    template: str,
    user_msg: str,
    assistant_msg: str,
    extra: Optional[dict[str, Any]] = None,
) -> str:
    """Fill the prompt template with conversation fields and current date."""
    payload = {"user_msg": user_msg, "assistant_msg": assistant_msg, "curr_date": date.today().isoformat()}
    if extra:
        payload.update(extra)
    try:
        return template.format(**payload)
    except KeyError as exc:
        logger.warning("[extractor] prompt template missing key: %s", exc)
        return template


async def extract_json_prompt(
    template: str,
    user_msg: str,
    assistant_msg: str,
    timeout_s: int,
    *,
    max_tokens: int,
    require_key: str,
    require_list: bool = False,
    extra: Optional[dict[str, Any]] = None,
) -> Optional[dict]:
    """Fill prompt, run memory LLM, parse JSON, and verify expected top-level key."""
    prompt = fill_prompt(template, user_msg, assistant_msg, extra=extra)
    raw = await run_llm_with_prompt(prompt, timeout_s=timeout_s, max_tokens=max_tokens)
    if raw is None:
        return None
    parsed = parse_json(raw, require_key=require_key)
    if not isinstance(parsed, dict) or require_key not in parsed:
        return None
    if require_list and not isinstance(parsed.get(require_key), list):
        return None
    return parsed


@dataclass
class BaseState:
    client: object = None
    model_name: Optional[str] = None
    client_lock: object = field(default_factory=asyncio.Lock)
    client_identity_key: tuple | None = None


_STATE = BaseState()


def process_state() -> BaseState:
    return _STATE
