"""Store what the extractors found: L1 profile, L2 procedures, L3 relations, session task.

Every writer returns the entries the turn card shows and raises when its layer could not take them;
the outbox then runs the job again, and the receipts left in each layer keep that from writing twice.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, replace
from typing import Awaitable, Callable, Optional

from core.foundation.config.settings import settings
from core.foundation.db import engine as db_engine
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import ChatSession
from core.foundation.infra.concurrency.background import run_effect
from core.memory.audit import record as audit_record
from core.memory.audit import record_batch as audit_record_batch
from core.memory.context import MemoryContext
from core.memory.graph.contract import parse_relation, parse_relations
from core.memory.graph.store import write_graph_relations
from core.memory.profile import service as profile
from core.memory.sanitizer import sanitize
from core.memory.vector.health import milvus_breaker
from core.memory.vector.procedures import (
    find_procedure_by_effect_id,
    find_similar_procedure,
    reinforce_procedure_entry,
    save_procedure_entry,
)
from core.memory.writing.router import ExtractorType

logger = logging.getLogger(__name__)

_LAYER_PROFILE = "L1"
_LAYER_PROCEDURE = "L2"
_LAYER_GRAPH = "L3"


async def write_layered(results: dict[ExtractorType, dict], ctx: MemoryContext) -> list[dict]:
    """Dispatch each extractor's output to its layer and return all written items."""
    written: list[dict] = []
    for kind, write in _WRITERS.items():
        if data := results.get(kind):
            written += await write(data, ctx)
    return written


async def _write_relations_to_neo4j(data: dict, ctx: MemoryContext) -> list[dict]:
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
            rejected_audit.append(
                {
                    "action": "write_rejected",
                    "layer": _LAYER_GRAPH,
                    "confidentiality": "internal",
                    "content": relation.text,
                    "reason": f"sanitizer: {','.join(hits) or 'classified'}",
                }
            )
            continue
        if clean := parse_relation(
            {**relation.to_dict(), "source": source.text, "target": target.text}
        ):
            accepted.append(clean)

    if rejected_audit:
        await audit_record_batch(ctx, rejected_audit)
    if not accepted:
        return []
    rows = await write_graph_relations(ctx, accepted)
    if not rows:
        raise RuntimeError("graph writer returned no rows for accepted relations")

    texts = [f"{r['source']} → {r['relationship']} → {r['target']}" for r in rows]
    await audit_record_batch(
        ctx,
        [
            {
                "action": "write",
                "layer": _LAYER_GRAPH,
                "memory_id": r["relation_id"],
                "content": text,
                "reason": "graph_extractor",
            }
            for r, text in zip(rows, texts)
        ],
    )
    logger.info("[writer:graph] wrote or reinforced %d relations to L3", len(rows))
    return [
        {
            "layer": _LAYER_GRAPH,
            "kind": "graph_relation",
            "handle": r["relation_id"],
            "text": text,
            "action": (
                "replay" if r["replayed"] else "reinforce" if r["seen_count"] > 1 else "write"
            ),
        }
        for r, text in zip(rows, texts)
    ]


async def _write_identity(data: dict, ctx: MemoryContext) -> list[dict]:
    facts = [f for f in data.get("facts") or [] if isinstance(f, dict)]
    # The audit row of the batch carries the level of its last stored fact.
    for fact in facts:
        if fact.get("field") and fact.get("value"):
            ctx = replace(ctx, confidentiality=fact.get("confidentiality", "internal"))
    return await _write_profile("identity", [(f.get("field"), f.get("value")) for f in facts], ctx)


async def _write_preferences(data: dict, ctx: MemoryContext) -> list[dict]:
    facts = [
        (f.get("field"), f"{f.get('value', '')}（{f.get('strength', 'weak')}）")
        for f in data.get("facts") or []
        if isinstance(f, dict)
    ]
    return await _write_profile("preference", facts, ctx)


async def _write_profile(namespace: str, facts: list[tuple], ctx: MemoryContext) -> list[dict]:
    fields = [
        (f"{namespace}.{field}", str(value), f"extractor:{namespace}:{field}")
        for field, value in facts
        if field and value
    ]
    return [
        {
            "layer": _LAYER_PROFILE,
            "kind": namespace,
            "handle": i["key"],
            "text": i["value"],
            "action": i["action"],
        }
        for i in await profile.upsert_fields(ctx, fields)
    ]


@dataclass(frozen=True)
class _Procedure:
    """One extracted rule, cleaned and ready for L2."""

    text: str
    why: str
    applies_to: str
    strength: str
    sanitizer_hits: list[str]
    # What a replay of the same outbox job recognises this rule by; None outside the outbox.
    effect_id: Optional[str]

    def written(self, handle: str, action: str, *, text: str = "") -> dict:
        """How the turn card shows it."""
        return {
            "layer": _LAYER_PROCEDURE,
            "kind": "procedure",
            "handle": handle,
            "text": text or self.text,
            "why": self.why,
            "applies_to": self.applies_to,
            "action": action,
        }


def _parse_procedures(items: list, ctx: MemoryContext) -> tuple[list[_Procedure], list[dict]]:
    """The storable rules among ``items``, and audit entries for those the sanitizer refused."""
    accepted, rejected_audit = [], []
    for item in items:
        if not isinstance(item, dict) or not (rule := (item.get("rule") or "").strip()):
            continue
        san = sanitize(rule)
        if san.reject:
            rejected_audit.append(
                {
                    "action": "write_rejected",
                    "layer": _LAYER_PROCEDURE,
                    "confidentiality": "internal",
                    "reason": f"sanitizer: {','.join(san.hits)}",
                }
            )
            continue
        digest = hashlib.sha256(san.text.encode("utf-8")).hexdigest()[:16]
        accepted.append(
            _Procedure(
                text=san.text,
                why=(item.get("why") or "")[:200],
                applies_to=(item.get("applies_to") or "")[:80],
                strength="strong" if item.get("strength") == "strong" else "weak",
                sanitizer_hits=san.hits,
                effect_id=f"{ctx.effect_id}:{digest}" if ctx.effect_id else None,
            )
        )
    return accepted, rejected_audit


async def _write_procedures_to_milvus(data: dict, ctx: MemoryContext) -> list[dict]:
    """Store procedural rules in L2 with replay dedup, near-dup reinforcement, and strength-tiered TTL."""
    if milvus_breaker.is_open():
        raise RuntimeError("milvus circuit breaker is open")

    procedures, rejected_audit = _parse_procedures(data.get("procedures") or [], ctx)
    written: list[dict] = []
    # Receipts this job left on each entry; reinforcing an entry again must keep them.
    receipts: dict[str, list[str]] = {}
    for procedure in procedures:
        entry = await _store_procedure(procedure, ctx, receipts)
        written.append(entry)
        if procedure.effect_id:
            receipts.setdefault(str(entry["handle"]), []).append(procedure.effect_id)

    if rejected_audit:
        await audit_record_batch(ctx, rejected_audit)
    if written:
        logger.info("[writer:procedural] wrote %d procedures to L2", len(written))
    return written


async def _store_procedure(
    procedure: _Procedure, ctx: MemoryContext, receipts: dict[str, list[str]]
) -> dict:
    """Recognise a replay, reinforce a near-duplicate, or save a new entry."""
    effect_id = procedure.effect_id
    if replayed := await find_procedure_by_effect_id(ctx, effect_id or ""):
        return procedure.written(str(replayed["id"]), "replay", text=replayed.get("memory") or "")

    if similar := await find_similar_procedure(ctx, procedure.text):
        memory_id = str(similar["id"])
        await reinforce_procedure_entry(
            similar, effect_id=effect_id, candidate_receipts=receipts.get(memory_id, [])
        )
        return procedure.written(memory_id, "reinforce", text=similar.get("memory") or "")

    cfg = settings.memory
    strong = procedure.strength == "strong"
    memory_id = await save_procedure_entry(
        ctx=ctx,
        content=procedure.text,
        ttl_days=cfg.procedure_ttl_days if strong else cfg.procedure_weak_ttl_days,
        sanitizer_hits=procedure.sanitizer_hits,
        memory_meta={
            "why": procedure.why,
            "applies_to": procedure.applies_to,
            "strength": procedure.strength,
            "seen_count": 1,
            "outbox_effect_id": effect_id,
            "outbox_effect_ids": [effect_id] if effect_id else [],
        },
    )
    return procedure.written(memory_id, "write")


def _save_session_task(chat_id: str, task: dict) -> None:
    with db_engine.SessionLocal() as session:
        merge_json(
            session,
            ChatSession.extra_data,
            ChatSession.chat_id == chat_id,
            {"session_memory": task},
        )
        session.commit()


async def _write_session_task(data: dict, ctx: MemoryContext) -> list[dict]:
    """Write the session task working set into ``chats.metadata.session_memory``; the card does not
    show it."""
    task = data.get("session_task")
    if isinstance(task, dict) and task and ctx.chat_id:
        await run_effect(_save_session_task, ctx.chat_id, task)
        await audit_record(ctx, action="write", layer="session", reason="session_task_update")
    return []


_WRITERS: dict[ExtractorType, Callable[[dict, MemoryContext], Awaitable[list[dict]]]] = {
    ExtractorType.IDENTITY: _write_identity,
    ExtractorType.PREFERENCE: _write_preferences,
    ExtractorType.PROCEDURAL: _write_procedures_to_milvus,
    ExtractorType.GRAPH: _write_relations_to_neo4j,
    ExtractorType.TASK: _write_session_task,
}
