"""Observe which control turns an endpoint's thinking off, and settle it once per model.

:func:`probe_thinking_off` sends one short request with no switch; a reply without thinking
settles ``not_thinking`` (nothing to send). Otherwise it stops at the first candidate whose
reply carries no thinking (a 400/422 refuses that candidate); nothing working settles
``unavailable``. A network, auth or 5xx failure is inconclusive and writes nothing.

The answer is probed on save, backfilled at startup, and as a last resort settled once on
first use. What the controls are and how they are sent is
:mod:`core.models.thinking.thinking_off`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace
from typing import Any, Optional

import httpx
from core.foundation.db.threads import run_in_session
from core.models import repository
from core.models.completions.endpoint import Endpoint, build_request, turns
from core.models.constants import (
    THINKING_OFF_CANDIDATES,
    THINKING_OFF_NOT_THINKING,
    THINKING_OFF_UNAVAILABLE,
)
from core.models.probing.target import ProbeTarget
from core.models.thinking import thinking_off as controls

logger = logging.getLogger(__name__)

_PROBE_PROMPT = "1+1=?"
# Thinking comes first, so a few tokens are enough to see it; a model that does not think
# answers within them.
_PROBE_MAX_TOKENS = 32
_PROBE_TIMEOUT_S = 20.0
# Status codes with which an endpoint refuses a request body it does not accept.
_REJECTED_STATUS = frozenset({400, 422})
# Seconds an inconclusive first-use probe is remembered before the endpoint is tried again.
_RETRY_AFTER_S = 60.0


class _Inconclusive(Exception):
    """The endpoint gave no answer about thinking."""


async def _still_thinks(
    client: httpx.AsyncClient, endpoint: Endpoint, control: str
) -> Optional[bool]:
    """Whether the reply under ``control`` carries thinking; None when the endpoint refuses it."""
    url, headers, body = build_request(
        endpoint,
        turns(_PROBE_PROMPT),
        temperature=0,
        max_tokens=_PROBE_MAX_TOKENS,
        thinking_off=control,
    )
    response = await client.post(url, headers=headers, json=body)
    if response.status_code == 200:
        try:
            return controls.reply_thinks(response.json(), responses=endpoint.speaks_responses)
        except ValueError:
            raise _Inconclusive from None
    if response.status_code in _REJECTED_STATUS:
        return None
    logger.info(
        "[models] thinking-off probe %s (%s): HTTP %s",
        endpoint.model_name,
        control,
        response.status_code,
    )
    raise _Inconclusive


async def probe_thinking_off(
    endpoint: Endpoint, *, timeout: float = _PROBE_TIMEOUT_S
) -> Optional[str]:
    """Observe which control turns this endpoint's thinking off.

    The requests are the ones auxiliary calls send, on the wire the endpoint is driven over.
    Returns the control, or None when inconclusive (network, auth, 5xx, a refused baseline).
    Never raises.
    """
    if not (endpoint.base_url or "").strip() or not endpoint.model_name:
        return None
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            baseline = await _still_thinks(client, endpoint, THINKING_OFF_NOT_THINKING)
            if baseline is None:
                return None
            if not baseline:
                return THINKING_OFF_NOT_THINKING
            for control in THINKING_OFF_CANDIDATES:
                if await _still_thinks(client, endpoint, control) is False:
                    return control
    except _Inconclusive:
        return None
    except Exception as exc:  # noqa: BLE001 - reported, never fatal
        logger.info(
            "[models] thinking-off probe %s failed: %s: %s",
            endpoint.model_name,
            type(exc).__name__,
            exc,
        )
        return None
    return THINKING_OFF_UNAVAILABLE


# ── Save time and startup backfill ───────────────────────────────────


async def autofill_thinking_off(target: ProbeTarget) -> bool:
    """Record how to turn a chat endpoint's thinking off, in ``target.extra``; True when written.

    Shared by model save and the startup backfill: a recorded value is kept (the caller
    clears it when the endpoint changed), non-OpenAI-wire endpoints are skipped, an
    inconclusive probe writes nothing.
    """
    if controls.stored_control(target.extra) or not controls.probes_apply(target.provider):
        return False
    control = await probe_thinking_off(
        Endpoint(
            base_url=target.base_url,
            api_key=target.api_key,
            model_name=target.model_name,
            provider=target.provider or "openai_compatible",
            api_protocol=target.extra.get("api_protocol"),
        )
    )
    if control is None:
        return False
    controls.record_control(target.extra, control)
    logger.info("[models] thinking-off control for %s: %s", target.model_name, control)
    return True


# ── First use ────────────────────────────────────────────────────────


@dataclass
class _ProcessState:
    failed_at: dict[str, float] = field(default_factory=dict)
    inflight: dict[str, "asyncio.Future[Optional[str]]"] = field(default_factory=dict)


_STATE = _ProcessState()


def process_state() -> _ProcessState:
    return _STATE


def _persist(db, provider_id: str, key: str, control: str) -> bool:
    """Record ``control`` on the row unless its endpoint changed or it is already settled."""
    row = repository.get_provider(db, provider_id)
    if row is None:
        return False
    extra = dict(row.extra_config or {})
    current = controls.fingerprint(
        row.base_url, row.model_name, getattr(row, "provider", "") or "", extra.get("api_protocol")
    )
    if current != key or controls.stored_control(extra):
        return False
    controls.record_control(extra, control)
    repository.update_provider(db, provider_id, extra_config=extra)
    return True


async def _settle(endpoint: Endpoint, key: str) -> Optional[str]:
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
    controls.process_state().settled[key] = control
    logger.info("[models] thinking-off control for %s settled on first use: %s", model, control)
    if endpoint.provider_id:
        try:
            await run_in_session(_persist, endpoint.provider_id, key, control)
        except Exception as exc:  # noqa: BLE001 - the process keeps the answer either way
            logger.warning("[models] could not persist thinking-off control for %s: %s", model, exc)
    return control


async def settle_endpoint(endpoint: Endpoint, *, wait_s: Optional[float] = None) -> Endpoint:
    """``endpoint`` with its control settled: recorded, settled earlier, or probed now.

    Concurrent first uses share one probe. A caller waits at most ``wait_s`` for it (its
    own request budget); the probe then finishes in the background. When the probe is
    inconclusive or still running, the endpoint comes back unchanged and requests send
    the unsettled default.
    """
    if endpoint.thinking_off or not controls.probes_apply(endpoint.provider):
        return endpoint
    key = endpoint.thinking_off_key
    known = controls.process_state().settled.get(key)
    if known is None:
        inflight = process_state().inflight
        pending = inflight.get(key)
        if pending is None:
            pending = inflight[key] = asyncio.ensure_future(_settle(endpoint, key))
            pending.add_done_callback(lambda _f: inflight.pop(key, None))
        try:
            known = await asyncio.wait_for(asyncio.shield(pending), timeout=wait_s)
        except asyncio.TimeoutError:
            known = None  # still probing: this call goes on unsettled
    return replace(endpoint, thinking_off=known) if known else endpoint


def settle_in_background(endpoint: Endpoint) -> None:
    """Start settling ``endpoint``'s control without waiting (synchronous callers).

    No-op without a running event loop or when already settled or in flight.
    """
    if endpoint.thinking_off or not controls.probes_apply(endpoint.provider):
        return
    key = endpoint.thinking_off_key
    if key in controls.process_state().settled or key in process_state().inflight:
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
    switch, and its control is settled in the background for later builds.
    """
    endpoint = Endpoint.from_resolved(resolved)
    if endpoint.thinking_off:
        return endpoint.thinking_off
    settle_in_background(endpoint)
    return controls.control_or_unsettled(None, endpoint.thinking_off_key)
