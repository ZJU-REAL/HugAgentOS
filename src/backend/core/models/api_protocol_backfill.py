"""Startup backfill for missing or stale ``extra_config.api_protocol`` entries."""

from __future__ import annotations

import asyncio
import copy
import logging

logger = logging.getLogger(__name__)


def _needs_probe(extra: dict) -> bool:
    from core.models.constants import PROBE_VERSION

    if extra.get("api_protocol_source") != "probe":
        return not extra.get("api_protocol")
    return int(extra.get("api_protocol_probe_version") or 1) < PROBE_VERSION


def _needs_protocol_probe(provider_name: str, extra: dict) -> bool:
    from core.models.providers.registry import get_spec

    return _needs_probe(extra) and get_spec(provider_name).speaks_responses


def _pending_probes(db, wanted):
    """在用的对话上游里 ``wanted(provider, extra)`` 为真的那些。"""
    from core.models.repository import list_providers

    pending = []
    for provider in list_providers(db):
        if provider.provider_type != "chat" or not provider.is_active:
            continue
        extra = provider.extra_config or {}
        name = getattr(provider, "provider", "") or ""
        if not wanted(name, extra):
            continue
        pending.append(
            (
                provider.provider_id,
                provider.model_name,
                provider.base_url,
                provider.api_key,
                dict(extra),
                name,
            )
        )
    return pending


def _save_extra(db, updates) -> int:
    """Add what the probes found to the current rows; returns how many were written.

    Each update is ``(pending probe, extra)`` with the probed copy of ``extra_config``. The
    probes take seconds, in which an administrator may have saved the provider: a changed
    endpoint or an answer saved by hand wins, and every other key stays as saved.
    """
    from core.models.repository import get_provider, update_provider

    written = 0
    for (provider_id, model_name, base_url, api_key, before, name), extra in updates:
        row = get_provider(db, provider_id, lock=True)
        if row is None or (row.model_name, row.base_url, row.api_key, row.provider or "") != (
            model_name, base_url, api_key, name
        ):
            continue
        current = dict(row.extra_config or {})
        found = {key: value for key, value in extra.items() if before.get(key) != value}
        if not found or any(current.get(key) != before.get(key) for key in found):
            continue
        update_provider(db, provider_id, extra_config={**current, **found})
        written += 1
    return written


async def backfill_missing_api_protocol() -> int:
    """Probe active chat providers lacking a current protocol record and persist results."""
    from core.db.threads import run_in_session
    from core.models.constants import PROBE_VERSION
    from core.models.providers.protocol_probe import detect_api_protocol

    pending = await run_in_session(_pending_probes, _needs_protocol_probe)
    if not pending:
        return 0

    results = await asyncio.gather(
        *(
            detect_api_protocol(base_url=base_url, api_key=api_key, model_name=model_name)
            for _, model_name, base_url, api_key, _, _ in pending
        ),
        return_exceptions=True,
    )
    updates = []
    for probe, result in zip(pending, results):
        model_name = probe[1]
        if isinstance(result, BaseException) or not getattr(result, "found", False):
            logger.info(
                "[startup] api_protocol 未能探测 %s：%s",
                model_name, result if isinstance(result, BaseException) else "; ".join(result.notes),
            )
            continue
        updates.append((probe, {
            "api_protocol": result.protocol,
            "api_protocol_source": "probe",
            "api_protocol_probe_version": PROBE_VERSION,
        }))
        logger.info("[startup] api_protocol 已探明 %s -> %s（%s）", model_name, result.protocol, "; ".join(result.notes))
    return await run_in_session(_save_extra, updates) if updates else 0


async def _autofill_pending(wanted, autofill) -> int:
    """对 ``wanted`` 的上游逐个跑 ``autofill``（就地改 extra），落库并返回写入的条数。"""
    from core.db.threads import run_in_session

    pending = await run_in_session(_pending_probes, wanted)
    if not pending:
        return 0

    extras = [copy.deepcopy(probe[4]) for probe in pending]
    written = await asyncio.gather(
        *(
            autofill(
                provider=name,
                base_url=base_url,
                api_key=api_key,
                model_name=model_name,
                extra=extra,
            )
            for (_, model_name, base_url, api_key, _, name), extra in zip(pending, extras)
        )
    )
    updates = [(probe, extra) for probe, extra, wrote in zip(pending, extras, written) if wrote]
    return await run_in_session(_save_extra, updates) if updates else 0


async def backfill_missing_reasoning_field() -> int:
    """给还没记录思考字段的对话上游补上（规则见 ``autofill_reasoning_field``），返回写入的条数。"""
    from core.models.reasoning_fields import autofill_reasoning_field

    return await _autofill_pending(
        lambda _name, extra: "reasoning_field" not in extra, autofill_reasoning_field
    )


async def backfill_missing_thinking_off() -> int:
    """给还没记录关思考方式的对话上游补上（规则见 ``autofill_thinking_off``），返回写入的条数。

    依赖上面先补好的 ``api_protocol``：关思考的方式是在端点自己那条线上观察出来的。
    """
    from core.models.thinking_off import autofill_thinking_off, stored_control

    return await _autofill_pending(
        lambda _name, extra: stored_control(extra) is None, autofill_thinking_off
    )
