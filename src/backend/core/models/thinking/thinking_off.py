"""How to turn a chat model's thinking off: settled once per model, stored in ``extra_config``.

Endpoints disagree on the switch. vLLM-served Qwen reads ``chat_template_kwargs.enable_thinking``,
DashScope's compatible mode reads a top-level ``enable_thinking``, OpenAI-style reasoning
models read ``reasoning_effort`` (``reasoning.effort`` on the Responses wire), and some Qwen
deployments only honour the ``/no_think`` soft switch in the prompt. Sending every switch
to every endpoint is wrong both ways: strict endpoints reject unknown fields, lenient ones
ignore them and keep thinking.

So the switch is observed, not guessed from the model name
(:mod:`core.models.probing.thinking_off`), and stored as ``extra_config.thinking_off``; the
request path only reads it. Until it is settled a request sends ``chat_template_kwargs``,
except auxiliary calls on the Responses wire, which send nothing.

Thinking-off stays a caller's intent ("fast" mode, auxiliary calls); this module only
translates it to the wire, without any IO. All reading and writing of the key happens here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from core.models.constants import (
    THINKING_OFF_CANDIDATES,
    THINKING_OFF_EFFORT_MINIMAL,
    THINKING_OFF_EFFORT_NONE,
    THINKING_OFF_NOT_THINKING,
    THINKING_OFF_PROMPT,
    THINKING_OFF_TEMPLATE_KWARGS,
    THINKING_OFF_TOP_LEVEL,
    THINKING_OFF_UNAVAILABLE,
)
from core.models.providers.registry import get_spec
from core.models.thinking.reasoning_fields import (
    chat_reasoning_text,
    is_responses_reasoning_item,
    responses_output_text,
    responses_reasoning_text,
)

_KEY = "thinking_off"

_VALUES = frozenset({THINKING_OFF_NOT_THINKING, THINKING_OFF_UNAVAILABLE, *THINKING_OFF_CANDIDATES})
_EFFORT_VALUE = {THINKING_OFF_EFFORT_NONE: "none", THINKING_OFF_EFFORT_MINIMAL: "minimal"}
# Sent while an endpoint's control is not settled.
_UNSETTLED = THINKING_OFF_TEMPLATE_KWARGS

_PROMPT_SWITCH = "/no_think"
# Thinking inlined into the answer by endpoints without a reasoning parser.
_THINK_TAG_RE = re.compile(r"<think>(.*?)(?:</think>|$)", re.DOTALL)


@dataclass
class _ProcessState:
    # Controls settled in this process (first use), keyed by fingerprint, so a row whose
    # write is not yet visible, or a probe that could not be persisted, is not re-probed.
    settled: dict[str, str] = field(default_factory=dict)


_STATE = _ProcessState()


def process_state() -> _ProcessState:
    return _STATE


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
    """The control to send: recorded, else settled in this process, else the unsettled
    default (the template switch when ``legacy_switch``, else nothing)."""
    known = stored or process_state().settled.get(key)
    if known:
        return known
    return _UNSETTLED if legacy_switch else THINKING_OFF_NOT_THINKING


def template_kwargs_on(reasoning_effort: str | int | None) -> dict[str, Any]:
    """``chat_template_kwargs`` with thinking on (the Qwen/minimax switch).

    Turning thinking off is not a template matter for every endpoint; it goes through the
    control probed per model (:func:`wire_fields`).
    """
    if reasoning_effort is None:
        return {"enable_thinking": True}
    if reasoning_effort == "medium":
        return {"thinking": True}
    return {"thinking": True, "reasoning_effort": reasoning_effort}


def wire_fields(control: str, *, responses: bool) -> dict[str, Any]:
    """Request-body fields that turn thinking off under ``control`` (top level of the body)."""
    if control == THINKING_OFF_TEMPLATE_KWARGS:
        return {"chat_template_kwargs": {"enable_thinking": False}}
    if control == THINKING_OFF_TOP_LEVEL:
        return {"enable_thinking": False}
    effort = _EFFORT_VALUE.get(control)
    if effort:
        return {"reasoning": {"effort": effort}} if responses else {"reasoning_effort": effort}
    return {}


def uses_prompt_switch(control: str) -> bool:
    return control == THINKING_OFF_PROMPT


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
        return control != THINKING_OFF_NOT_THINKING
    extra = extra or {}
    if "reasoning_field" in extra:
        return bool(extra["reasoning_field"])
    return None


def _thinking_text(text: str) -> bool:
    return any(match.strip() for match in _THINK_TAG_RE.findall(text or ""))


def reply_thinks(payload: dict, *, responses: bool) -> bool:
    """Whether a non-streamed reply carries thinking (a field, inline tags or counted tokens)."""
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    if responses:
        output = [item for item in payload.get("output") or [] if isinstance(item, dict)]
        reasoning = [item for item in output if is_responses_reasoning_item(item)]
        if responses_reasoning_text(reasoning).strip():
            return True
        text = responses_output_text(payload)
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
    spec = get_spec(provider)
    return spec.engine == "openai" and spec.id != "azure_openai"
