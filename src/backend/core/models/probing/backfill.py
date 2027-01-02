"""Startup backfill of endpoint facts missing from ``extra_config`` or probed by an older check."""

from __future__ import annotations

import asyncio
import copy
import logging
from dataclasses import replace
from typing import Awaitable, Callable

from core.foundation.db.threads import run_in_session
from core.models import repository
from core.models.constants import PROBE_VERSION
from core.models.probing import protocol_probe, reasoning_field, thinking_off
from core.models.probing.endpoint_checks import record_api_protocol
from core.models.probing.target import ProbeTarget
from core.models.providers.registry import get_spec
from core.models.thinking.thinking_off import stored_control

logger = logging.getLogger(__name__)

# A target as read from the database, and its ``extra_config`` with the probes' answers added.
_Finding = tuple[ProbeTarget, dict]


def _needs_probe(extra: dict) -> bool:
    if extra.get("api_protocol_source") != "probe":
        return not extra.get("api_protocol")
    return int(extra.get("api_protocol_probe_version") or 1) < PROBE_VERSION


def _needs_protocol_probe(target: ProbeTarget) -> bool:
    return _needs_probe(target.extra) and get_spec(target.provider).speaks_responses


def _pending(db, wanted: Callable[[ProbeTarget], bool]) -> list[ProbeTarget]:
    """在用的对话上游里 ``wanted`` 为真的那些。"""
    targets = [
        ProbeTarget.from_row(row)
        for row in repository.list_providers(db)
        if row.provider_type == "chat" and row.is_active
    ]
    return [target for target in targets if wanted(target)]


def _save_findings(db, findings: list[_Finding]) -> int:
    """Add what the probes found to the current rows; returns how many were written.

    The probes take seconds, in which an administrator may have saved the provider: a changed
    endpoint or an answer saved by hand wins, and every other key stays as saved.
    """
    written = 0
    for target, extra in findings:
        row = repository.get_provider(db, target.provider_id, lock=True)
        if row is None or not target.same_endpoint(row):
            continue
        before, current = target.extra, dict(row.extra_config or {})
        found = {key: value for key, value in extra.items() if before.get(key) != value}
        if not found or any(current.get(key) != before.get(key) for key in found):
            continue
        repository.update_provider(db, target.provider_id, extra_config={**current, **found})
        written += 1
    return written


async def backfill_missing_api_protocol() -> int:
    """Probe active chat providers lacking a current protocol record and persist results."""
    pending = await run_in_session(_pending, _needs_protocol_probe)
    results = await asyncio.gather(
        *(
            protocol_probe.detect_api_protocol(
                base_url=target.base_url, api_key=target.api_key, model_name=target.model_name
            )
            for target in pending
        ),
        return_exceptions=True,
    )
    findings: list[_Finding] = []
    for target, result in zip(pending, results):
        if isinstance(result, BaseException) or not getattr(result, "found", False):
            logger.info(
                "[startup] api_protocol 未能探测 %s：%s",
                target.model_name,
                result if isinstance(result, BaseException) else "; ".join(result.notes),
            )
            continue
        extra: dict = {}
        record_api_protocol(extra, result)
        findings.append((target, extra))
        logger.info(
            "[startup] api_protocol 已探明 %s -> %s（%s）",
            target.model_name,
            result.protocol,
            "; ".join(result.notes),
        )
    return await run_in_session(_save_findings, findings) if findings else 0


async def _autofill_pending(
    wanted: Callable[[ProbeTarget], bool], autofill: Callable[[ProbeTarget], Awaitable[bool]]
) -> int:
    """对 ``wanted`` 的上游逐个跑 ``autofill``（就地改 extra），落库并返回写入的条数。"""
    pending = await run_in_session(_pending, wanted)
    probed = [replace(target, extra=copy.deepcopy(target.extra)) for target in pending]
    written = await asyncio.gather(*(autofill(target) for target in probed))
    findings = [
        (target, found.extra) for target, found, wrote in zip(pending, probed, written) if wrote
    ]
    return await run_in_session(_save_findings, findings) if findings else 0


async def backfill_missing_reasoning_field() -> int:
    """给还没记录思考字段的对话上游补上（规则见 ``autofill_reasoning_field``），返回写入的条数。"""
    return await _autofill_pending(
        lambda target: "reasoning_field" not in target.extra,
        reasoning_field.autofill_reasoning_field,
    )


async def backfill_missing_thinking_off() -> int:
    """给还没记录关思考方式的对话上游补上（规则见 ``autofill_thinking_off``），返回写入的条数。

    依赖上面先补好的 ``api_protocol``：关思考的方式是在端点自己那条线上观察出来的。
    """
    return await _autofill_pending(
        lambda target: stored_control(target.extra) is None, thinking_off.autofill_thinking_off
    )
