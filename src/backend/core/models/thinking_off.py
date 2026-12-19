"""How to turn a chat model's thinking off: settled once per model, stored in ``extra_config``.

Endpoints disagree on the switch. vLLM-served Qwen reads ``chat_template_kwargs.enable_thinking``,
DashScope's compatible mode reads a top-level ``enable_thinking``, OpenAI-style reasoning
models read ``reasoning_effort`` (``reasoning.effort`` on the Responses wire), and some Qwen
deployments only honour the ``/no_think`` soft switch in the prompt. Sending every switch
to every endpoint is wrong both ways: strict endpoints reject unknown fields, lenient ones
ignore them and keep thinking.

So the switch is a fact about the endpoint, observed rather than guessed from the model
name. :func:`probe_thinking_off` sends one short request with no switch; a reply without
thinking settles ``not_thinking`` (nothing to send). Otherwise it tries each candidate in
turn and stops at the first one whose reply carries no thinking; a 400/422 means the
endpoint refused that candidate. Nothing working settles ``unavailable``. A network, auth
or 5xx failure is inconclusive and writes nothing.

The answer is stored as ``extra_config.thinking_off``: probed on save, backfilled at startup
for rows saved before this existed, and as a last resort settled once on first use and
persisted. The request path only reads it. Until it is settled, a request sends what it
sent before this existed (``chat_template_kwargs``, except auxiliary calls on the Responses
wire, which sent nothing).

Thinking-off stays a caller's intent ("fast" mode, auxiliary calls); this module only
translates the intent to the wire. All reading and writing of the key happens here.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

_KEY = "thinking_off"

# The closed set of values ``extra_config.thinking_off`` may hold.
_NOT_THINKING = "not_thinking"  # the model does not think by default; nothing to send
_TEMPLATE_KWARGS = "chat_template_kwargs"  # {"chat_template_kwargs": {"enable_thinking": false}}
_TOP_LEVEL = "enable_thinking"  # {"enable_thinking": false} at the request root
_EFFORT_NONE = "reasoning_effort_none"  # reasoning_effort / reasoning.effort = "none"
_EFFORT_MINIMAL = "reasoning_effort_minimal"  # reasoning_effort / reasoning.effort = "minimal"
_PROMPT = "no_think_prompt"  # "/no_think" ahead of the latest user message
_UNAVAILABLE = "unavailable"  # the model thinks and no candidate turns it off

# Probe order. The template switch goes first: it is what every endpoint received before
# this was probed, so an endpoint it works for keeps the exact request it had.
_CANDIDATES = (_TEMPLATE_KWARGS, _TOP_LEVEL, _EFFORT_NONE, _EFFORT_MINIMAL, _PROMPT)
_VALUES = frozenset({_NOT_THINKING, _UNAVAILABLE, *_CANDIDATES})
_EFFORT_VALUE = {_EFFORT_NONE: "none", _EFFORT_MINIMAL: "minimal"}
# Sent while an endpoint's control is not settled: the request every endpoint got before.
_UNSETTLED = _TEMPLATE_KWARGS

_PROMPT_SWITCH = "/no_think"
_PROBE_PROMPT = "1+1=?"
# Thinking comes first, so a few tokens are enough to see it; a model that does not think
# answers within them.
_PROBE_MAX_TOKENS = 32
_PROBE_TIMEOUT_S = 20.0
# Status codes with which an endpoint refuses a request body it does not accept.
_REJECTED_STATUS = frozenset({400, 422})
# Seconds an inconclusive first-use probe is remembered before the endpoint is tried again.
_RETRY_AFTER_S = 60.0
# Thinking inlined into the answer by endpoints without a reasoning parser.
_THINK_TAG_RE = re.compile(r"<think>(.*?)(?:</think>|$)", re.DOTALL)


# ── Pure helpers (no IO) ─────────────────────────────────────────────


def stored_control(extra: Optional[dict]) -> Optional[str]:
    """The recorded control, or None when this model's control is not settled."""
    value = (extra or {}).get(_KEY)
    return value if value in _VALUES else None


def record_control(extra: dict, control: str) -> None:
    """Write ``control`` into ``extra`` (in place)."""
    extra[_KEY] = control


def forget_control(extra: dict) -> None:
    """Drop the recorded control (the endpoint changed and must be probed again)."""
    extra.pop(_KEY, None)


def fingerprint(base_url: str, model_name: str, provider: str, api_protocol: Optional[str]) -> str:
    """What the control is a fact about: the endpoint, the model and the wire."""
    return "|".join(
        ((base_url or "").strip().rstrip("/"), model_name or "", provider or "", api_protocol or "")
    )


def control_or_unsettled(stored: Optional[str], key: str, *, legacy_switch: bool = True) -> str:
    """The control to send: recorded, else settled in this process, else what the caller
    sent before controls were probed (the template switch when ``legacy_switch``, else nothing).
    """
    known = stored or process_state().settled.get(key)
    if known:
        return known
    return _UNSETTLED if legacy_switch else _NOT_THINKING


def wire_fields(control: str, *, responses: bool) -> dict[str, Any]:
    """Request-body fields that turn thinking off under ``control`` (top level of the body)."""
    if control == _TEMPLATE_KWARGS:
        return {"chat_template_kwargs": {"enable_thinking": False}}
    if control == _TOP_LEVEL:
        return {"enable_thinking": False}
    effort = _EFFORT_VALUE.get(control)
    if effort:
        return {"reasoning": {"effort": effort}} if responses else {"reasoning_effort": effort}
    return {}


def uses_prompt_switch(control: str) -> bool:
    return control == _PROMPT


def _prefixed(content: Any) -> Any:
    if isinstance(content, str):
        return f"{_PROMPT_SWITCH}\n{content}"
    if isinstance(content, list):
        for index, part in enumerate(content):
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                updated = list(content)
                updated[index] = {**part, "text": f"{_PROMPT_SWITCH}\n{part['text']}"}
                return updated
        return [{"type": "text", "text": _PROMPT_SWITCH}, *content]
    return content


def with_prompt_switch(messages: Iterable[Any]) -> list[Any]:
    """A copy of ``messages`` (chat rows or Responses input items) with the soft switch
    ahead of the latest user message. Nothing else changes."""
    rows = list(messages)
    for index in range(len(rows) - 1, -1, -1):
        row = rows[index]
        if isinstance(row, dict) and row.get("role") == "user":
            rows[index] = {**row, "content": _prefixed(row.get("content"))}
            break
    return rows


def apply_to_body(body: dict, control: str, *, responses: bool) -> None:
    """Turn thinking off in a hand-built request body (in place)."""
    body.update(wire_fields(control, responses=responses))
    if uses_prompt_switch(control):
        list_key = "input" if responses else "messages"
        body[list_key] = with_prompt_switch(body.get(list_key) or [])


def model_thinks(extra: Optional[dict], control: Optional[str] = None) -> Optional[bool]:
    """Whether this model thinks when nothing turns it off; None when no probe has told.

    The thinking-off probe's baseline is exactly such a request, so its answer decides. A
    recorded ``reasoning_field`` is the fallback: it was probed with thinking switched on,
    so an empty one means the model does not think, a named one that it does.
    """
    control = control or stored_control(extra)
    if control:
        return control != _NOT_THINKING
    extra = extra or {}
    if "reasoning_field" in extra:
        return bool(extra["reasoning_field"])
    return None


def _thinking_text(text: str) -> bool:
    return any(match.strip() for match in _THINK_TAG_RE.findall(text or ""))


def reply_thinks(payload: dict, *, responses: bool) -> bool:
    """Whether a non-streamed reply carries thinking (a field, inline tags or counted tokens)."""
    from core.models.reasoning_fields import (
        chat_reasoning_text,
        is_responses_reasoning_item,
        responses_reasoning_text,
    )

    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    if responses:
        output = [item for item in payload.get("output") or [] if isinstance(item, dict)]
        reasoning = [item for item in output if is_responses_reasoning_item(item)]
        if responses_reasoning_text(reasoning).strip():
            return True
        text = "".join(
            str(block.get("text") or "")
            for item in output
            for block in item.get("content") or []
            if isinstance(block, dict) and block.get("type") == "output_text"
        )
        details = usage.get("output_tokens_details")
    else:
        choices = payload.get("choices") or [{}]
        message = (choices[0] or {}).get("message") or {}
        if chat_reasoning_text(message).strip():
            return True
        text = str(message.get("content") or "")
        details = usage.get("completion_tokens_details")
    if isinstance(details, dict) and int(details.get("reasoning_tokens") or 0) > 0:
        return True
    return _thinking_text(text)


def probes_apply(provider: str) -> bool:
    """Only OpenAI-wire endpoints take these switches; Azure's transport strips extra fields."""
    from core.models.providers.registry import get_spec

    spec = get_spec(provider)
    return spec.engine == "openai" and spec.id != "azure_openai"


# ── Probe ────────────────────────────────────────────────────────────


async def probe_thinking_off(endpoint: Any, *, timeout: float = _PROBE_TIMEOUT_S) -> Optional[str]:
    """Observe which control turns this endpoint's thinking off.

    ``endpoint`` is a :class:`core.models.completions.single_turn.Endpoint`; the requests
    are the ones auxiliary calls send, on the wire the endpoint is driven over. Returns
    the control, or None when inconclusive (network, auth, 5xx, a refused baseline).
    Never raises.
    """
    import httpx

    from core.models.completions.single_turn import build_request, turns

    if not (endpoint.base_url or "").strip() or not endpoint.model_name:
        return None
    responses = endpoint.speaks_responses
    messages = turns(_PROBE_PROMPT)

    async def _send(client, control: str):
        url, headers, body = build_request(
            endpoint,
            messages,
            temperature=0,
            max_tokens=_PROBE_MAX_TOKENS,
            thinking_off=control,
        )
        response = await client.post(url, headers=headers, json=body)
        if response.status_code == 200:
            try:
                return "ok", reply_thinks(response.json(), responses=responses)
            except ValueError:
                return "inconclusive", None
        if response.status_code in _REJECTED_STATUS:
            return "rejected", None
        logger.info(
            "[models] thinking-off probe %s (%s): HTTP %s",
            endpoint.model_name,
            control,
            response.status_code,
        )
        return "inconclusive", None

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            outcome, thinks = await _send(client, _NOT_THINKING)
            if outcome != "ok":
                return None
            if not thinks:
                return _NOT_THINKING
            for control in _CANDIDATES:
                outcome, thinks = await _send(client, control)
                if outcome == "inconclusive":
                    return None
                if outcome == "ok" and not thinks:
                    return control
    except Exception as exc:  # noqa: BLE001 - reported, never fatal
        logger.info(
            "[models] thinking-off probe %s failed: %s: %s",
            endpoint.model_name,
            type(exc).__name__,
            exc,
        )
        return None
    return _UNAVAILABLE


def _endpoint(provider: str, base_url: str, api_key: str, model_name: str, extra: dict):
    from core.models.completions.single_turn import Endpoint

    return Endpoint(
        base_url=base_url,
        api_key=api_key,
        model_name=model_name,
        provider=provider or "openai_compatible",
        api_protocol=extra.get("api_protocol"),
    )


# ── Save time and startup backfill ───────────────────────────────────


async def autofill_thinking_off(
    *, provider: str, base_url: str, api_key: str, model_name: str, extra: dict
) -> bool:
    """Record how to turn a chat endpoint's thinking off, in *extra*; True when written.

    Shared by model save and the startup backfill: a recorded value is kept (the caller
    clears it when the endpoint changed), non-OpenAI-wire endpoints are skipped, an
    inconclusive probe writes nothing.
    """
    if stored_control(extra) or not probes_apply(provider):
        return False
    control = await probe_thinking_off(_endpoint(provider, base_url, api_key, model_name, extra))
    if control is None:
        return False
    record_control(extra, control)
    logger.info("[models] thinking-off control for %s: %s", model_name, control)
    return True


# ── First use ────────────────────────────────────────────────────────


@dataclass
class _ProcessState:
    # Controls settled in this process (first use), keyed by fingerprint, so a row whose
    # write is not yet visible, or a probe that could not be persisted, is not re-probed.
    settled: dict[str, str] = field(default_factory=dict)
    failed_at: dict[str, float] = field(default_factory=dict)
    inflight: dict[str, "asyncio.Future[Optional[str]]"] = field(default_factory=dict)


_STATE = _ProcessState()


def process_state() -> _ProcessState:
    return _STATE


def _persist(db, provider_id: str, key: str, control: str) -> bool:
    """Record ``control`` on the row unless its endpoint changed or it is already settled."""
    from core.models.repository import get_provider, update_provider

    row = get_provider(db, provider_id)
    if row is None:
        return False
    extra = dict(row.extra_config or {})
    current = fingerprint(
        row.base_url, row.model_name, getattr(row, "provider", "") or "", extra.get("api_protocol")
    )
    if current != key or stored_control(extra):
        return False
    record_control(extra, control)
    update_provider(db, provider_id, extra_config=extra)
    return True


async def _settle(endpoint: Any, key: str) -> Optional[str]:
    state = process_state()
    failed = state.failed_at.get(key)
    if failed is not None and time.monotonic() - failed < _RETRY_AFTER_S:
        return None
    model = endpoint.model_name
    control = await probe_thinking_off(endpoint)
    if control is None:
        state.failed_at[key] = time.monotonic()
        logger.info("[models] thinking-off control for %s not settled on first use", model)
        return None
    state.failed_at.pop(key, None)
    state.settled[key] = control
    logger.info("[models] thinking-off control for %s settled on first use: %s", model, control)
    if endpoint.provider_id:
        from core.db.threads import run_in_session

        try:
            await run_in_session(_persist, endpoint.provider_id, key, control)
        except Exception as exc:  # noqa: BLE001 - the process keeps the answer either way
            logger.warning("[models] could not persist thinking-off control for %s: %s", model, exc)
    return control


async def settle_endpoint(endpoint: Any, *, wait_s: Optional[float] = None) -> Any:
    """``endpoint`` with its control settled: recorded, settled earlier, or probed now.

    Concurrent first uses share one probe. A caller waits at most ``wait_s`` for it (its
    own request budget); the probe then finishes in the background. When the probe is
    inconclusive or still running, the endpoint comes back unchanged and requests send
    the unsettled default.
    """
    if endpoint.thinking_off or not probes_apply(endpoint.provider):
        return endpoint
    key = endpoint.thinking_off_key
    state = process_state()
    known = state.settled.get(key)
    if known is None:
        pending = state.inflight.get(key)
        if pending is None:
            pending = asyncio.ensure_future(_settle(endpoint, key))
            state.inflight[key] = pending
            pending.add_done_callback(lambda _f: state.inflight.pop(key, None))
        try:
            known = await asyncio.wait_for(asyncio.shield(pending), timeout=wait_s)
        except asyncio.TimeoutError:
            known = None  # still probing: this call goes on unsettled
    return replace(endpoint, thinking_off=known) if known else endpoint


def settle_in_background(endpoint: Any) -> None:
    """Start settling ``endpoint``'s control without waiting (synchronous callers).

    No-op without a running event loop or when already settled or in flight.
    """
    if endpoint.thinking_off or not probes_apply(endpoint.provider):
        return
    key = endpoint.thinking_off_key
    state = process_state()
    if key in state.settled or key in state.inflight:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    task = asyncio.ensure_future(settle_endpoint(endpoint))
    task.add_done_callback(lambda t: t.cancelled() or t.exception())



def control_for_model(resolved: Any) -> str:
    """The control a model built from ``resolved`` (a ``ResolvedModelConfig``) sends when
    its caller wants thinking off. Never waits: an unsettled endpoint gets the template
    switch it always got, and its control is settled in the background for later builds.
    """
    from core.models.completions.single_turn import Endpoint

    endpoint = Endpoint.from_resolved(resolved)
    if endpoint.thinking_off:
        return endpoint.thinking_off
    settle_in_background(endpoint)
    return control_or_unsettled(None, endpoint.thinking_off_key)
