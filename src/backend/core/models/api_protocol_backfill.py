"""Startup backfill for missing or stale ``extra_config.api_protocol`` entries."""

from __future__ import annotations

import asyncio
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


def _save_extra(db, updates):
    from core.models.repository import update_provider

    for provider_id, extra in updates:
        update_provider(db, provider_id, extra_config=extra)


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
    for (provider_id, model_name, _, _, extra, _), result in zip(pending, results):
        if isinstance(result, BaseException) or not getattr(result, "found", False):
            logger.info(
                "[startup] api_protocol 未能探测 %s：%s",
                model_name, result if isinstance(result, BaseException) else "; ".join(result.notes),
            )
            continue
        extra.update({
            "api_protocol": result.protocol,
            "api_protocol_source": "probe",
            "api_protocol_probe_version": PROBE_VERSION,
        })
        updates.append((provider_id, extra))
        logger.info("[startup] api_protocol 已探明 %s -> %s（%s）", model_name, result.protocol, "; ".join(result.notes))
    if updates:
        await run_in_session(_save_extra, updates)
    return len(updates)


async def backfill_missing_reasoning_field() -> int:
    """给还没记录思考字段的对话上游补上（规则见 ``autofill_reasoning_field``），返回写入的条数。"""
    from core.db.threads import run_in_session
    from core.models.reasoning_fields import autofill_reasoning_field

    pending = await run_in_session(
        _pending_probes, lambda _name, extra: "reasoning_field" not in extra
    )
    if not pending:
        return 0

    written = await asyncio.gather(
        *(
            autofill_reasoning_field(
                provider=name,
                base_url=base_url,
                api_key=api_key,
                model_name=model_name,
                extra=extra,
            )
            for _, model_name, base_url, api_key, extra, name in pending
        )
    )
    updates = [
        (provider_id, extra)
        for (provider_id, _, _, _, extra, _), wrote in zip(pending, written)
        if wrote
    ]
    if updates:
        await run_in_session(_save_extra, updates)
    return len(updates)


async def backfill_missing_thinking_off() -> int:
    """给还没记录关思考方式的对话上游补上（规则见 ``autofill_thinking_off``），返回写入的条数。

    依赖上面先补好的 ``api_protocol``：关思考的方式是在端点自己那条线上观察出来的。
    """
    from core.db.threads import run_in_session
    from core.models.thinking_off import autofill_thinking_off, stored_control

    pending = await run_in_session(
        _pending_probes, lambda _name, extra: stored_control(extra) is None
    )
    if not pending:
        return 0

    written = await asyncio.gather(
        *(
            autofill_thinking_off(
                provider=name,
                base_url=base_url,
                api_key=api_key,
                model_name=model_name,
                extra=extra,
            )
            for _, model_name, base_url, api_key, extra, name in pending
        )
    )
    updates = [
        (provider_id, extra)
        for (provider_id, _, _, _, extra, _), wrote in zip(pending, written)
        if wrote
    ]
    if updates:
        await run_in_session(_save_extra, updates)
    return len(updates)
