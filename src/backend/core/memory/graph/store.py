"""Read and write L3 graph relations in Neo4j."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Sequence, TypeVar

from core.foundation.config.settings import settings
from core.foundation.infra.concurrency.background import run_effect
from core.foundation.infra.failures import record_best_effort_failure
from core.memory.context import MemoryContext
from core.memory.graph import contract as graph_contract

_T = TypeVar("_T")

UPSERT_CYPHER = """
MERGE (s:MemoryEntity {
  scope_user_id: $scope_user_id, workspace_id: $workspace_id, key: $source_key
})
ON CREATE SET s.created_at = datetime()
SET s.name = $source, s.entity_type = $source_type, s.last_seen_at = datetime()
MERGE (t:MemoryEntity {
  scope_user_id: $scope_user_id, workspace_id: $workspace_id, key: $target_key
})
ON CREATE SET t.created_at = datetime()
SET t.name = $target, t.entity_type = $target_type, t.last_seen_at = datetime()
MERGE (s)-[r:MEMORY_RELATION {relation_id: $relation_id}]->(t)
ON CREATE SET r.created_at = datetime(), r.seen_count = 0, r.weight = 1.0, r.active = true
WITH r,
     CASE
       WHEN $effect_id <> '' AND $effect_id IN coalesce(r.outbox_effect_ids, []) THEN true
       ELSE false
     END AS replayed
FOREACH (_ IN CASE WHEN replayed THEN [] ELSE [1] END |
  SET r.predicate = $predicate,
      r.relationship = $relationship,
      r.last_seen_at = datetime(),
      r.seen_count = coalesce(r.seen_count, 0) + 1,
      r.confidence = CASE
        WHEN coalesce(r.confidence, 0.0) > $confidence THEN r.confidence
        ELSE $confidence
      END,
      r.author_user_id = $author_user_id,
      r.chat_id = $chat_id,
      r.evidence_hash = $evidence_hash,
      r.outbox_effect_ids = CASE
        WHEN $effect_id = '' THEN coalesce(r.outbox_effect_ids, [])
        ELSE coalesce(r.outbox_effect_ids, []) + [$effect_id]
      END
)
RETURN r.relation_id AS relation_id, r.seen_count AS seen_count, replayed
"""

_RELATION_MATCH = """
MATCH (s:MemoryEntity)-[r:MEMORY_RELATION]->(t:MemoryEntity)
WHERE s.scope_user_id = $scope_user_id
  AND s.workspace_id = $workspace_id
  AND coalesce(r.active, true) = true
"""

_RELATION_RETURN = """
RETURN r.relation_id AS relation_id,
       s.name AS source, s.entity_type AS source_type,
       r.predicate AS predicate, r.relationship AS relationship,
       t.name AS target, t.entity_type AS target_type,
       coalesce(r.confidence, 0.0) AS confidence,
       coalesce(r.seen_count, 1) AS seen_count,
       coalesce(r.weight, 1.0) AS weight,
       toString(r.last_seen_at) AS last_seen_at
ORDER BY coalesce(r.weight, 1.0) DESC, coalesce(r.seen_count, 1) DESC, r.last_seen_at DESC
LIMIT $limit
"""

LIST_CYPHER = _RELATION_MATCH + _RELATION_RETURN
SEARCH_CYPHER = (
    _RELATION_MATCH
    + "  AND (toLower($search_text) CONTAINS toLower(s.name) OR toLower($search_text) CONTAINS toLower(t.name))\n"
    + _RELATION_RETURN
)

logger = logging.getLogger(__name__)


def get_driver():
    """Lazily create the thread-safe Neo4j driver; failures are retryable."""
    if not (settings.memory.enabled and settings.memory.graph_enabled):
        return None
    state = process_state()
    if state.driver is not None:
        return state.driver
    with state.driver_lock:
        if state.driver is not None:
            return state.driver
        try:
            from neo4j import GraphDatabase

            driver = GraphDatabase.driver(
                settings.memory.neo4j_url,
                auth=(settings.memory.neo4j_username, settings.memory.neo4j_password),
                connection_timeout=3.0,
            )
            driver.verify_connectivity()
            state.driver = driver
            if not state.schema_ready:
                ensure_schema(driver)
                state.schema_ready = True
            logger.info("[GraphMemory] Neo4j L3 initialized")
            return state.driver
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[GraphMemory] initialization failed; L3 disabled for this attempt: %s", exc
            )
            state.driver = None
            return None


def reset_driver() -> None:
    state = process_state()
    with state.driver_lock:
        current, state.driver = state.driver, None
        state.schema_ready = False
    if current is not None:
        try:
            current.close()
        except Exception as fallback_error:
            record_best_effort_failure("core.memory.graph.store:_reset_driver", fallback_error)


def _with_session(op_name: str, default: _T, fn: Callable[[Any], _T]) -> _T:
    driver = get_driver()
    if driver is None:
        return default
    try:
        with driver.session() as session:
            return fn(session)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[GraphMemory] %s failed: %s", op_name, exc)
        reset_driver()
        return default


def ensure_schema(driver) -> None:
    statements = (
        "CREATE CONSTRAINT memory_entity_scope_key IF NOT EXISTS "
        "FOR (n:MemoryEntity) REQUIRE (n.scope_user_id, n.workspace_id, n.key) IS UNIQUE",
        "CREATE INDEX memory_relation_id IF NOT EXISTS "
        "FOR ()-[r:MEMORY_RELATION]-() ON (r.relation_id)",
    )
    try:
        with driver.session() as session:
            for statement in statements:
                session.run(statement).consume()
    except Exception as exc:
        logger.warning("[GraphMemory] schema setup skipped: %s", exc)


def write_sync(
    ctx: MemoryContext, relations: Sequence[graph_contract.GraphRelation]
) -> list[Dict[str, Any]]:
    evidence_hash = hashlib.sha256(
        f"{ctx.chat_id or ''}|{ctx.message_id or ''}".encode("utf-8")
    ).hexdigest()

    def _run(session) -> list[Dict[str, Any]]:
        rows: list[Dict[str, Any]] = []
        for relation in relations:
            relation_id = graph_contract.relation_id_for(
                relation,
                scope_user_id=ctx.effective_scope_user_id,
                workspace_id=ctx.workspace_id,
            )
            record = session.run(
                UPSERT_CYPHER,
                scope_user_id=ctx.effective_scope_user_id,
                workspace_id=ctx.workspace_id or "default",
                source_key=graph_contract.entity_key(relation.source, relation.source_type),
                source=relation.source,
                source_type=relation.source_type,
                target_key=graph_contract.entity_key(relation.target, relation.target_type),
                target=relation.target,
                target_type=relation.target_type,
                relation_id=relation_id,
                predicate=relation.predicate,
                relationship=relation.relationship,
                confidence=relation.confidence,
                author_user_id=ctx.user_id,
                chat_id=ctx.chat_id or "",
                evidence_hash=evidence_hash,
                effect_id=ctx.effect_id or "",
            ).single()
            if record is not None:
                rows.append(
                    {
                        **relation.to_dict(),
                        "relation_id": str(record["relation_id"]),
                        "seen_count": int(record["seen_count"] or 1),
                        "replayed": bool(record["replayed"]),
                    }
                )
        return rows

    return _with_session("write", [], _run)


async def write_graph_relations(
    ctx: MemoryContext, relations: Sequence[graph_contract.GraphRelation]
) -> list[Dict[str, Any]]:
    return await run_effect(write_sync, ctx, list(relations)) if relations else []


def read_sync(
    *, scope_user_id: str, workspace_id: str, limit: int, query: str = ""
) -> list[Dict[str, Any]]:
    statement = SEARCH_CYPHER if query.strip() else LIST_CYPHER
    return _with_session(
        "read",
        [],
        lambda session: [
            dict(r)
            for r in session.run(
                statement,
                scope_user_id=scope_user_id,
                workspace_id=workspace_id or "default",
                search_text=query.strip(),
                limit=max(1, min(int(limit), 200)),
            )
        ],
    )


async def list_graph_relations(
    scope_user_id: str, *, workspace_id: str = "default", limit: int = 30
) -> list[Dict[str, Any]]:
    return await asyncio.to_thread(
        read_sync, scope_user_id=scope_user_id, workspace_id=workspace_id, limit=limit
    )


async def search_graph_relations(
    scope_user_id: str,
    query: str,
    *,
    workspace_id: str = "default",
    limit: int = 5,
) -> list[Dict[str, Any]]:
    if not query.strip():
        return []
    return await asyncio.to_thread(
        read_sync, scope_user_id=scope_user_id, workspace_id=workspace_id, limit=limit, query=query
    )


def update_relation_state(
    relation_id: str,
    *,
    scope_user_id: str,
    weight: Optional[float] = None,
    active: Optional[bool] = None,
) -> bool:
    if not relation_id:
        return False
    sets, params = [], {"relation_id": relation_id, "scope_user_id": scope_user_id}
    if weight is not None:
        sets.append("r.weight = $weight")
        params["weight"] = max(0.0, min(1.0, float(weight)))
    if active is not None:
        sets.append("r.active = $active")
        params["active"] = bool(active)
    if not sets:
        return False
    query = (
        "MATCH (s:MemoryEntity)-[r:MEMORY_RELATION {relation_id: $relation_id}]->() "
        f"WHERE s.scope_user_id = $scope_user_id SET {', '.join(sets)} RETURN count(r) AS touched"
    )
    return _with_session(
        "update_relation_state",
        False,
        lambda s: bool((r := s.run(query, **params).single()) and int(r["touched"] or 0) > 0),
    )


def delete_sync(relation_id: str, *, scope_user_id: str) -> bool:
    query = """
    MATCH (s:MemoryEntity)-[r:MEMORY_RELATION {relation_id: $relation_id}]->(t)
    WHERE s.scope_user_id = $scope_user_id
    DELETE r
    WITH s, t, count(*) AS deleted
    OPTIONAL MATCH (s)-[sr]-()
    WITH s, t, deleted, count(sr) AS s_degree
    FOREACH (_ IN CASE WHEN s_degree = 0 THEN [1] ELSE [] END | DELETE s)
    WITH t, deleted
    OPTIONAL MATCH (t)-[tr]-()
    WITH t, deleted, count(tr) AS t_degree
    FOREACH (_ IN CASE WHEN t_degree = 0 THEN [1] ELSE [] END | DELETE t)
    RETURN deleted
    """
    return _with_session(
        "delete",
        False,
        lambda s: bool(
            (r := s.run(query, relation_id=relation_id, scope_user_id=scope_user_id).single())
            and int(r["deleted"] or 0) > 0
        ),
    )


async def delete_graph_relation(relation_id: str, *, scope_user_id: str) -> bool:
    if not relation_id:
        return False
    return await asyncio.to_thread(delete_sync, relation_id, scope_user_id=scope_user_id)


@dataclass
class GraphState:
    driver: object = None
    driver_lock: object = field(default_factory=threading.Lock)
    schema_ready: bool = False


_STATE = GraphState()


def process_state() -> GraphState:
    return _STATE
