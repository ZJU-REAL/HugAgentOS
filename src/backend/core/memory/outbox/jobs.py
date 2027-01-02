"""Durable memory outbox: what each kind of job does.

A finished turn is a ``pipeline`` job: it extracts, then admits one ``candidate`` job per kind of
memory found, in the transaction that keeps the extraction. A ``candidate`` stores its memories;
``settlement``, admitted when all of a turn's jobs ended, writes what the turn card shows.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

from core.foundation.db.models import MemoryOutbox
from core.foundation.db.threads import run_db
from core.foundation.infra.hashing import stable_json_hash
from core.foundation.infra.time import utc_now
from core.memory.access import authorized_memory_context
from core.memory.context import MemoryContext
from core.memory.outbox import common
from core.memory.outbox.settlement_port import memory_settlement
from core.memory.profile import service as profile
from core.memory.sanitizer import sanitize
from core.memory.vector import entries
from core.memory.writing.gate import MemoryGateUnavailable, llm_write_gate
from core.memory.writing.router import (
    ExtractorType,
    classify_conversation,
    run_extractors_with_timeout,
)
from core.memory.writing.trajectory import load_recent_trajectory
from core.memory.writing.writers import write_layered

_LAYER_BY_EXTRACTOR = {
    ExtractorType.IDENTITY: "L1:identity",
    ExtractorType.PREFERENCE: "L1:preference",
    ExtractorType.PROCEDURAL: "L2:procedural",
    ExtractorType.GRAPH: "L3:graph",
    ExtractorType.TASK: "session:task",
}


async def _update_settlement_entry(ctx: MemoryContext, target_id: str, text: str) -> None:
    if ctx.message_id:
        await run_db(memory_settlement().update_entry_text, ctx.message_id, target_id, text)


async def _extract_candidates(payload: dict[str, Any]) -> dict[ExtractorType, dict]:
    cfg = common.settings.memory
    ctx = common.context_from_payload(payload["ctx"])
    user_message = str(payload.get("user_message") or "")
    assistant_message = str(payload.get("assistant_message") or "")
    classes = classify_conversation(user_message, assistant_message)
    trajectory = await load_recent_trajectory(ctx, user_message, assistant_message)
    if trajectory.verified_correction:
        classes.add(ExtractorType.PROCEDURAL)
    if classes and cfg.llm_gate_enabled:
        try:
            classes = await llm_write_gate(
                user_message,
                assistant_message,
                classes,
                timeout_s=cfg.gate_timeout_s,
                trajectory=trajectory,
            )
        except MemoryGateUnavailable as exc:
            raise common.RetryableMemoryError(str(exc)) from exc
    if not classes:
        return {}
    return await run_extractors_with_timeout(
        classes,
        user_message,
        assistant_message,
        timeout_s=cfg.extract_timeout_s,
        trajectory=trajectory,
    )


async def _write_candidate(
    extractor: ExtractorType, data: dict[str, Any], ctx: MemoryContext
) -> list[dict]:
    return await write_layered({extractor: data}, ctx)


def _checkpoint_pipeline_candidates(
    row: MemoryOutbox, ctx: MemoryContext, candidates: list[dict[str, Any]]
) -> list[str]:
    """Atomically persist extraction output and every child admission."""
    now = utc_now()
    child_ids: list[str] = []
    with common.SessionLocal() as db:
        pipeline = (
            db.query(MemoryOutbox)
            .filter_by(
                id=row.id, status="processing", lease_owner=row.lease_owner, job_kind="pipeline"
            )
            .first()
        )
        if pipeline is None:
            raise common.RetryableMemoryError("pipeline lease was lost before candidate checkpoint")
        durable_candidates = dict(pipeline.result_json or {}).get("extracted_candidates")
        if isinstance(durable_candidates, list):
            candidates = durable_candidates

        ctx_payload = common.context_payload(ctx)
        for candidate in candidates:
            try:
                extractor = ExtractorType(str(candidate["extractor"]))
            except (KeyError, ValueError) as exc:
                raise ValueError("invalid extractor checkpoint") from exc
            data = candidate.get("data")
            if not isinstance(data, dict) or not data:
                continue
            layer = _LAYER_BY_EXTRACTOR[extractor]
            candidate_hash = stable_json_hash({"extractor": extractor.value, "data": data})
            existing = (
                db.query(MemoryOutbox.id)
                .filter_by(
                    message_id=pipeline.message_id, layer=layer, candidate_hash=candidate_hash
                )
                .first()
            )
            if existing is not None:
                child_ids.append(str(existing[0]))
                continue
            child_id = f"mout_{uuid.uuid4().hex[:24]}"
            db.add(
                MemoryOutbox(
                    id=child_id,
                    parent_id=pipeline.id,
                    message_id=pipeline.message_id,
                    scope_key=pipeline.scope_key,
                    job_kind="candidate",
                    layer=layer,
                    candidate_hash=candidate_hash,
                    payload_json={"ctx": ctx_payload, "extractor": extractor.value, "data": data},
                    status="pending",
                    next_attempt_at=now,
                )
            )
            child_ids.append(child_id)

        pipeline.result_json = {"extracted_candidates": candidates, "candidate_job_ids": child_ids}
        pipeline.updated_at = now
        db.commit()
    return child_ids


def _job_context(row: MemoryOutbox) -> tuple[MemoryContext, dict[str, Any]]:
    """Whose job it is and its payload; writes made for the job carry its id as their receipt."""
    payload = dict(row.payload_json or {})
    ctx = common.context_from_payload(payload.get("ctx") or {})
    return replace(ctx, effect_id=row.id), payload


async def process_pipeline(row: MemoryOutbox) -> dict[str, Any]:
    payload = dict(row.payload_json or {})
    ctx = common.context_from_payload(payload.get("ctx") or {})
    candidates = dict(row.result_json or {}).get("extracted_candidates")
    if not isinstance(candidates, list):
        results = await _extract_candidates(payload)
        candidates = [
            {"extractor": extractor.value, "data": data}
            for extractor, data in results.items()
            if isinstance(data, dict) and data
        ]
    child_ids = await run_db(_checkpoint_pipeline_candidates, row, ctx, candidates)
    return {"candidate_job_ids": child_ids}


async def process_candidate(row: MemoryOutbox) -> list[dict]:
    ctx, payload = _job_context(row)
    return await _write_candidate(
        ExtractorType(str(payload["extractor"])), payload.get("data") or {}, ctx
    )


async def process_profile_compact(row: MemoryOutbox) -> dict[str, bool]:
    ctx, _payload = _job_context(row)
    return {"compacted": await profile.compact(ctx)}


async def process_profile_edit(row: MemoryOutbox) -> dict[str, Any]:
    ctx, payload = _job_context(row)
    key, text = str(payload.get("key") or ""), str(payload.get("text") or "")
    if not key or not text:
        raise ValueError("profile edit requires key and text")
    sanitized = sanitize(text)
    if sanitized.reject:
        raise ValueError("profile edit rejected by memory sanitizer")
    text = sanitized.text
    applied = await profile.upsert_fields(ctx, [(key, text, "user_edit")])
    await _update_settlement_entry(ctx, key, text)
    return {"key": key, "text": text, "applied": applied}


async def process_memory_edit(row: MemoryOutbox) -> dict[str, Any]:
    ctx, payload = _job_context(row)
    memory_id, text = str(payload.get("memory_id") or ""), str(payload.get("text") or "")
    if not memory_id or not text:
        raise ValueError("memory edit requires memory_id and text")
    if await authorized_memory_context(memory_id, ctx.effective_actor) is None:
        raise ValueError("memory not found for actor")
    await entries.update_memory(memory_id, text)
    await _update_settlement_entry(ctx, memory_id, text)
    return {"id": memory_id, "text": text}


def _settlement_facts(message_id: str) -> tuple[list[dict], bool]:
    with common.SessionLocal() as db:
        rows = db.query(MemoryOutbox).filter_by(message_id=message_id).all()
        items: list[dict] = []
        failed = False
        for row in rows:
            if row.job_kind != "settlement" and row.status == "quarantined":
                failed = True
            if row.job_kind == "candidate" and isinstance(row.result_json, list):
                items.extend(item for item in row.result_json if isinstance(item, dict))
        return items, failed


def _report_settlement(message_id: str, *, items: list[dict], failed: bool) -> dict[str, Any]:
    return memory_settlement().build_summary(
        message_id, session_factory=common.SessionLocal, items=items, failed=failed
    )


def _settle(message_id: str) -> dict[str, Any]:
    items, failed = _settlement_facts(message_id)
    return {
        "items": items,
        "failed": failed,
        "summary": _report_settlement(message_id, items=items, failed=failed),
    }


async def process_settlement(row: MemoryOutbox) -> dict[str, Any]:
    return await run_db(_settle, row.message_id)
