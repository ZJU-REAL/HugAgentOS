"""Structured memory retrieval: the prompt text is byte-stable, events carry no content, refs are scoped."""

import pytest

from core.memory.retrieval_types import (
    MemoryRetrievalResult,
    RetrievedRelation,
    build_memory_item,
    content_hash,
)
from core.memory.constants import LAYER_FACT, LAYER_GRAPH
from tests.db_support import memory_engine


def _to_result(raw_items, raw_relations):
    items = []
    for index, raw in enumerate(raw_items, start=1):
        typed = build_memory_item(raw, rank=index)
        if typed is not None:
            items.append(typed)
    relations = []
    for index, r in enumerate(raw_relations[:5], start=1):
        if not isinstance(r, dict):
            continue
        relations.append(
            RetrievedRelation(
                source=r.get("source", ""),
                relationship=r.get("relationship", ""),
                target=r.get("target", ""),
                rank=index,
            )
        )
    return MemoryRetrievalResult(items=tuple(items), relations=tuple(relations))


# ── Text equivalence ─────────────────────────────────────────────────────────


HEADER = "## 关于该用户的已知背景信息（来自历史会话记忆）"
TRIPLES = [{"source": f"s{i}", "relationship": "rel", "target": f"t{i}"} for i in range(8)]


@pytest.mark.parametrize(
    "raw_items, raw_relations, text",
    [
        ([], [], ""),
        ([{"id": "m1", "memory": " 用户偏好 Excel "}, {"id": "m2", "memory": "常驻杭州"}], [],
         HEADER + "\n- 用户偏好 Excel\n- 常驻杭州"),
        # Blank content is skipped but still counts as "not empty"; incomplete triples are dropped.
        ([{"id": "m1", "memory": "   "}], [], HEADER),
        ([], [{"source": "张三", "relationship": "", "target": "某公司"}], HEADER + "\n\n## 用户相关实体关系"),
        ([], TRIPLES, HEADER + "\n\n## 用户相关实体关系\n" + "\n".join(f"- s{i} → rel → t{i}" for i in range(5))),
    ],
)
def test_prompt_text_is_byte_stable(raw_items, raw_relations, text):
    assert _to_result(raw_items, raw_relations).to_text() == text


# ── Structured identity ──────────────────────────────────────────────────────


def test_event_payload_never_carries_raw_content():
    result = _to_result([{"id": "m1", "memory": "非常敏感的原文", "score": 0.8}], [])
    payload = result.to_event_payload()
    serialized = repr(payload)
    assert "非常敏感的原文" not in serialized
    assert payload["items"][0]["memory_id"] == "m1"
    assert payload["injected"] == 1


def test_relation_ref_shadow_records_the_graph_relation_id(monkeypatch):
    """The shadow row for an L3 relation must keep the store's own id.

    ``external_id=None`` made graph evidence unauditable: the ref existed but
    pointed at nothing that could be looked up in Neo4j.
    """
    from sqlalchemy.orm import sessionmaker

    import core.memory.ref_shadow as RS
    from core.db.models import MemoryRefShadow

    engine = memory_engine(tables=[MemoryRefShadow.__table__])
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(RS, "SessionLocal", factory)

    result = MemoryRetrievalResult(
        relations=(
            RetrievedRelation(
                source="项目北斗",
                relationship="依赖",
                target="统一身份认证平台",
                rank=1,
                relation_id="grel_abc123",
            ),
        )
    )
    refs = RS.record_retrieved_refs(result, user_id="u1")
    assert len(refs) == 1
    with factory() as db:
        row = db.query(MemoryRefShadow).one()
        assert row.layer == LAYER_GRAPH
        assert row.external_id == "grel_abc123"
        assert row.ref_id == refs[0]


def test_two_turns_surfacing_the_same_new_memory_both_count(monkeypatch):
    """The other turn stores a shared memory first; this turn's other memories must not be dropped."""
    from sqlalchemy.orm import sessionmaker

    import core.memory.ref_shadow as RS
    from core.db.models import MemoryRefShadow

    factory = sessionmaker(bind=memory_engine(tables=[MemoryRefShadow.__table__]))
    monkeypatch.setattr(RS, "SessionLocal", factory)

    def found(*rows):
        return MemoryRetrievalResult(items=tuple(
            build_memory_item({"id": ident, "memory": text}, rank=i) for i, (ident, text) in enumerate(rows, 1)
        ))

    RS.record_retrieved_refs(found(("m1", "shared")), user_id="u1")
    refs = RS.record_retrieved_refs(found(("m1-renumbered", "shared"), ("m2", "own")), user_id="u1", episode_id="e")
    assert len(refs) == 2
    with factory() as db:
        rows = {row.external_id: (row.seen_count, row.first_seen_episode_id) for row in db.query(MemoryRefShadow)}
    assert rows == {"m1-renumbered": (2, "e"), "m2": (1, "e")}


# ── Content hash / ref stability ─────────────────────────────────────────────


def test_ref_id_is_stable_across_external_id_churn():
    from core.memory.ref_shadow import build_ref_id

    # Same content, same user, same workspace → same ref, regardless of what the
    # external store calls it today. This is the whole point of the shadow map.
    args = dict(layer=LAYER_FACT, user_id="u1", workspace_id="default")
    ref_a = build_ref_id(content_hash=content_hash("偏好 Excel"), **args)
    ref_b = build_ref_id(content_hash=content_hash("偏好  Excel "), **args)
    assert ref_a == ref_b

    # Different user or workspace must not collide — refs are scoped.
    other_user = build_ref_id(
        layer=LAYER_FACT,
        user_id="u2",
        workspace_id="default",
        content_hash=content_hash("偏好 Excel"),
    )
    other_ws = build_ref_id(
        layer=LAYER_FACT,
        user_id="u1",
        workspace_id="ws-2",
        content_hash=content_hash("偏好 Excel"),
    )
    assert len({ref_a, other_user, other_ws}) == 3
