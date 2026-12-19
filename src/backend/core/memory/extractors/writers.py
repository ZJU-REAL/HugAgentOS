"""Dispatcher that persists extraction results across L1/L2/L3 and session memory."""

from __future__ import annotations

import hashlib
import logging
from typing import Optional

from core.config.settings import settings
from core.memory.audit import record as audit_record
from core.memory.audit import record_batch as audit_record_batch
from core.memory.context import MemoryContext
from core.memory.extractors.router import ExtractorType
from core.memory.graph import write_graph_relations
from core.memory.graph_contract import parse_relation, parse_relations
from core.memory.pipeline import milvus_breaker
from core.memory.sanitizer import sanitize
from core.memory.service import (
    find_procedure_by_effect_id,
    find_similar_procedure,
    reinforce_procedure_entry,
    save_procedure_entry,
)

logger = logging.getLogger(__name__)

LAYER_PROFILE = "L1"
LAYER_PROCEDURE = "L2"
LAYER_GRAPH = "L3"


async def _call_writer(fn, data: dict, ctx: MemoryContext, strict: bool):
    return await (fn(data, ctx, strict=True) if strict else fn(data, ctx))


async def write_layered(
    results: dict[ExtractorType, Optional[dict]],
    ctx: MemoryContext,
    *,
    strict: bool = False,
) -> list[dict]:
    """Dispatch each extractor's output to its layer and return all written items."""
    written: list[dict] = []
    for key, fn in (
        (ExtractorType.IDENTITY, _write_profile_from_identity),
        (ExtractorType.PREFERENCE, _write_profile_from_preference),
        (ExtractorType.PROCEDURAL, _write_procedures_to_milvus),
        (ExtractorType.GRAPH, _write_relations_to_neo4j),
    ):
        if data := results.get(key):
            written += await _call_writer(fn, data, ctx, strict)
    if task_data := results.get(ExtractorType.TASK):
        await _call_writer(_write_session_task, task_data, ctx, strict)
    return written


async def _write_relations_to_neo4j(data: dict, ctx: MemoryContext, *, strict: bool = False) -> list[dict]:
    """Sanitize and persist stable entity relations in L3."""
    if not settings.memory.graph_enabled:
        return []
    candidates = parse_relations(data.get("relations") or [])
    if not candidates:
        return []

    accepted, rejected_audit = [], []
    for relation in candidates:
        source, target = sanitize(relation.source), sanitize(relation.target)
        hits = list(source.hits) + list(target.hits)
        if source.reject or target.reject or hits:
            rejected_audit.append({
                "action": "write_rejected", "layer": LAYER_GRAPH, "confidentiality": "internal",
                "content": relation.text, "reason": f"sanitizer: {','.join(hits) or 'classified'}",
            })
            continue
        if clean := parse_relation({**relation.to_dict(), "source": source.text, "target": target.text}):
            accepted.append(clean)

    if rejected_audit:
        await audit_record_batch(ctx, rejected_audit)
    if not accepted:
        return []
    rows = await write_graph_relations(ctx, accepted)
    if not rows:
        if strict:
            raise RuntimeError("graph writer returned no rows for accepted relations")
        return []

    await audit_record_batch(ctx, [
        {
            "action": "write", "layer": LAYER_GRAPH, "memory_id": r["relation_id"],
            "content": f"{r['source']} → {r['relationship']} → {r['target']}", "reason": "graph_extractor",
        }
        for r in rows
    ])
    logger.info("[writer:graph] wrote or reinforced %d relations to L3", len(rows))
    return [
        {
            "layer": LAYER_GRAPH, "kind": "graph_relation", "handle": r["relation_id"],
            "text": f"{r['source']} → {r['relationship']} → {r['target']}",
            "action": "replay" if r.get("replayed") else ("reinforce" if int(r.get("seen_count") or 1) > 1 else "write"),
        }
        for r in rows
    ]


async def _write_profile_from_identity(data: dict, ctx: MemoryContext, *, strict: bool = False) -> list[dict]:
    return await _upsert_profile_facts(
        data, ctx, namespace="identity", value_fn=lambda f: str(f.get("value", "")),
        confidentiality_aware=True, strict=strict,
    )


async def _write_profile_from_preference(data: dict, ctx: MemoryContext, *, strict: bool = False) -> list[dict]:
    return await _upsert_profile_facts(
        data, ctx, namespace="preference",
        value_fn=lambda f: f"{f.get('value', '')}（{f.get('strength', 'weak')}）",
        confidentiality_aware=False, strict=strict,
    )


async def _upsert_profile_facts(
    data: dict, ctx: MemoryContext, *, namespace: str, value_fn, confidentiality_aware: bool, strict: bool = False,
) -> list[dict]:
    from core.memory.profile import upsert_fields

    fields: list[tuple[str, str, str | None]] = []
    target_ctx = ctx
    for f in data.get("facts") or []:
        if not isinstance(f, dict):
            continue
        field, value = f.get("field"), value_fn(f) if f else None
        if not field or not value:
            continue
        if confidentiality_aware:
            target_ctx = ctx.with_confidentiality(f.get("confidentiality", "internal"))
        fields.append((f"{namespace}.{field}", value, f"extractor:{namespace}:{field}"))
    if not fields:
        return []
    try:
        applied = await (upsert_fields(target_ctx, fields, strict=True) if strict else upsert_fields(target_ctx, fields))
    except Exception as exc:
        logger.warning("[writer:%s] batch upsert failed (n=%d): %s", namespace, len(fields), exc)
        if strict:
            raise
        return []
    return [
        {"layer": LAYER_PROFILE, "kind": namespace, "handle": i["key"], "text": i["value"], "action": i["action"]}
        for i in applied
    ]


def _record_receipt(confirmed: dict[str, list[str]], memory_id: str, effect_id: Optional[str]) -> None:
    if effect_id:
        receipts = confirmed.setdefault(memory_id, [])
        if effect_id not in receipts:
            receipts.append(effect_id)


def _proc_item(handle: str, text: str, why: str, applies_to: str, action: str) -> dict:
    return {
        "layer": LAYER_PROCEDURE, "kind": "procedure", "handle": handle,
        "text": text, "why": why, "applies_to": applies_to, "action": action,
    }


async def _write_procedures_to_milvus(data: dict, ctx: MemoryContext, *, strict: bool = False) -> list[dict]:
    """Store procedural rules in L2 with replay dedup, near-dup reinforcement, and strength-tiered TTL."""
    procedures = data.get("procedures") or []
    if milvus_breaker.is_open():
        logger.info("[writer:procedural] milvus breaker open, skipping %d procedures", len(procedures))
        if strict:
            raise RuntimeError("milvus circuit breaker is open")
        return []
    if not procedures:
        return []

    written: list[dict] = []
    rejected_audit: list[dict] = []
    confirmed_receipts: dict[str, list[str]] = {}
    for item in procedures:
        if not isinstance(item, dict) or not (rule := (item.get("rule") or "").strip()):
            continue
        san = sanitize(rule)
        if san.reject:
            rejected_audit.append({
                "action": "write_rejected", "layer": "L2", "confidentiality": "internal",
                "reason": f"sanitizer: {','.join(san.hits)}",
            })
            continue
        why = (item.get("why") or "")[:200]
        applies_to = (item.get("applies_to") or "")[:80]
        strength = "strong" if item.get("strength") == "strong" else "weak"
        effect_id = (
            f"{ctx.effect_id}:{hashlib.sha256(san.text.encode('utf-8')).hexdigest()[:16]}"
            if ctx.effect_id else None
        )

        if replayed := await find_procedure_by_effect_id(ctx, effect_id or "", strict=strict):
            mid = str(replayed["id"])
            _record_receipt(confirmed_receipts, mid, effect_id)
            written.append(_proc_item(mid, replayed.get("memory") or san.text, why, applies_to, "replay"))
            continue

        if similar := await find_similar_procedure(ctx, san.text):
            mid = str(similar["id"])
            reinforced = await (
                reinforce_procedure_entry(similar, strength=strength, effect_id=effect_id, candidate_receipts=confirmed_receipts.get(mid, []))
                if effect_id else reinforce_procedure_entry(similar, strength=strength)
            )
            if reinforced:
                _record_receipt(confirmed_receipts, mid, effect_id)
                written.append(_proc_item(mid, similar.get("memory") or san.text, why, applies_to, "reinforce"))
            elif strict:
                raise RuntimeError("procedure reinforcement failed")
            continue

        ttl_days = settings.memory.procedure_ttl_days if strength == "strong" else settings.memory.procedure_weak_ttl_days
        try:
            memory_id = await save_procedure_entry(
                ctx=ctx, content=san.text, source="procedural_extractor", tags=["procedure"],
                confidentiality="internal", ttl_days=ttl_days, evidence=why[:120], sanitizer_hits=san.hits,
                memory_meta={
                    "why": why, "applies_to": applies_to, "strength": strength, "seen_count": 1,
                    "outbox_effect_id": effect_id, "outbox_effect_ids": [effect_id] if effect_id else [],
                },
            )
        except Exception as exc:
            logger.warning("[writer:procedural] save failed: %s", exc)
            milvus_breaker.record_failure()
            if strict:
                raise
            continue

        milvus_breaker.record_success()
        if not memory_id:
            if strict:
                raise RuntimeError("procedure writer returned no memory id")
            continue
        _record_receipt(confirmed_receipts, str(memory_id), effect_id)
        written.append(_proc_item(memory_id, san.text, why, applies_to, "write"))

    if rejected_audit:
        await audit_record_batch(ctx, rejected_audit)
    if written:
        logger.info("[writer:procedural] wrote %d procedures to L2", len(written))
    return written


async def _write_session_task(data: dict, ctx: MemoryContext, *, strict: bool = False) -> int:
    """Write the session task working set into ``chats.metadata.session_memory``."""
    task = data.get("session_task")
    if not isinstance(task, dict) or not task or not ctx.chat_id:
        return 0
    try:
        from core.db.engine import SessionLocal
        from core.db.models import ChatSession
        from core.memory.executor import run_effect

        def _update():
            with SessionLocal() as session:
                if row := session.query(ChatSession).filter_by(chat_id=ctx.chat_id).first():
                    row.extra_data = {**(row.extra_data or {}), "session_memory": task}
                    session.commit()

        await run_effect(_update)
        await audit_record(ctx, action="write", layer="session", reason="session_task_update")
    except Exception as exc:
        logger.warning("[writer:task] failed: %s", exc)
        if strict:
            raise
        return 0
    return 1
