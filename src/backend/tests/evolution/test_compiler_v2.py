"""分层证据融合技能编译器 V2 — 端到端与边界测试."""

from core.db.models.evolution import EvolutionAgentProfile
from core.db.models.evolution import EvolutionEpisode
from core.db.models.evolution import EvolutionMemoryOp
from core.db.models.evolution import EvolutionTraceEvent
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import asyncio
import copy
from datetime import datetime, timedelta, timezone

import pytest

from core.db.engine import Base
from core.db.models import AdminSkill, ContentBlock
from core.db.models.evolution import (
    EvolutionCandidate,
    EvolutionCreditDecision,
    EvolutionEvidencePack,
    EvolutionPromotionLink,
    EvolutionRelease,
)
from core.evolution.assessment.applicability import load_manifest, manifest_permits
from core.evolution.constants import (
    REL_COMPILED_FROM,
    REL_CONSTRAINED_BY,
    REL_VALIDATED_BY,
    STATUS_CREATED,
    STATUS_REJECTED,
)
from core.evolution.cycle import activation as activation_module, activation_types as activation_types_module
from core.evolution.evidence import evidence_contract as EC, lineage as LN
from core.evolution.evidence.evidence_resolver import resolve_capability_pack
from core.evolution.evidence.exposure import filter_skill_ids
from core.evolution.generators import graph_scan as GS, skill_gen as skill_gen_module
from core.evolution.generators.graph_scan import OP_REWEIGHT_RELATION, OP_SUPERSEDE_RELATION
from core.evolution.generators.skill_candidate_engine import SkillCandidateSpec, create_skill_candidate
from core.evolution.generators.skill_evidence import DraftResult
from core.memory import graph as graph_module

_CREDIT = {"selected": "skill", "confidence": 0.8, "may_produce_candidate": True}
_REL = {
    "relation_id": "grel_dep1",
    "content_hash": "hash-dep1",
    "predicate": "depends_on",
    "confidence": 0.9,
    "workspace_id": "default",
}
_FAKE_BODY = (
    "## 不适用范围\n"
    "不适用于与项目A无关的查询，也不适用于需要修改数据的任务。\n\n"
    "## 适用条件\n"
    "当用户询问项目A的当前进展、里程碑或阻塞项时使用本技能。\n\n"
    "## 步骤\n"
    "1. 使用 `tool_a` 查询项目A的最新状态，确认返回里包含项目名称与更新时间。\n"
    "2. 核对返回的更新时间在最近一周内，超期则提示用户数据可能滞后。\n\n"
    "## 常见失败与处理\n"
    "查询为空时先确认项目名称拼写，再重试一次；仍为空则如实告知用户没有记录。\n"
)


_TABLES = [
    EvolutionEpisode.__table__,
    EvolutionTraceEvent.__table__,
    EvolutionCandidate.__table__,
    EvolutionRelease.__table__,
    EvolutionAgentProfile.__table__,
    EvolutionMemoryOp.__table__,
    EvolutionEvidencePack.__table__,
    EvolutionCreditDecision.__table__,
    EvolutionPromotionLink.__table__,
    AdminSkill.__table__,
    ContentBlock.__table__,  # skill and profile writes move the capability revision
]


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=_TABLES)
    factory = sessionmaker(bind=engine)
    import core.db.engine as engine_mod
    import core.evolution.cycle.activation as A
    import core.evolution.cycle.loop as L
    import core.memory.weights as weights_mod

    monkeypatch.setattr(engine_mod, "SessionLocal", factory)
    monkeypatch.setattr(A, "SessionLocal", factory)
    from core.evolution.cycle import episode_views, candidate_records, skill_release, profile_release
    for owner in (episode_views, candidate_records, skill_release, profile_release):
        monkeypatch.setattr(owner, "SessionLocal", factory)
    monkeypatch.setattr(weights_mod.process_state(), 'cache', {})
    session = factory()
    yield session
    session.close()


def _view(episode_id, *, verdict="success", tools=("tool_a", "tool_b"), user="u1",
          chat=None, tenant="default", task_type="finance", relations=()):
    return {
        "episode_id": episode_id,
        "chat_id": chat or f"c-{episode_id}",
        "user_id": user,
        "tenant_id": tenant,
        "verdict": verdict,
        "task_type": task_type,
        "tool_sequence": list(tools),
        "objective": "查一下项目A的进展",
        "graph_relations": list(relations),
        "graph_refs": [r.get("content_hash", "") for r in relations],
    }


def _pack_and_manifest(**overrides):
    pack = resolve_capability_pack(
        views=[_view(f"e{i}", relations=[_REL]) for i in range(3)],
        scope={"level": "workspace"},
        **overrides,
    )
    return pack, EC.build_manifest(pack, scope_level="workspace", risk_tier="high")


async def _fake_generate(**kwargs):
    return (
        {
            "skill_id": kwargs["skill_id"],
            "display_name": "项目进展核查",
            "description": "查询项目A进展时使用",
            "content": f"---\nname: x\n---\n\n{_FAKE_BODY}",
            "allowed_tools": ["tool_a"],
        },
        DraftResult(ok=True, attempts=1),
    )


def _spec(**overrides):
    defaults = dict(
        asset_id="auto-intent-abc",
        proposer="intent_engine",
        hypothesis="同一意图反复出现",
        views=[_view(f"e{i}", relations=[_REL]) for i in range(3)],
        procedures=[{"ref": "mref-1", "user_id": "u1", "rule": "先核验主体", "why": "口径要求"}],
        write_document=True,
    )
    defaults.update(overrides)
    return SkillCandidateSpec(**defaults)


def _materialisable_candidate(db, monkeypatch, *, graph_conflict=False, risk="medium", status="replay_passed"):
    monkeypatch.setattr(skill_gen_module, "generate_skill_document", _fake_generate)
    views = [_view(f"e{i}", relations=[_REL]) for i in range(3)]
    if graph_conflict:
        views.append(_view("e-conflict", relations=[dict(_REL, relation_id="grel_dep2", content_hash="hash-dep2")]))

    outcome = create_skill_candidate(_spec(views=views, risk_tier=risk), credit=_CREDIT, run_async=asyncio.run)
    assert outcome["status"] == STATUS_CREATED, outcome
    candidate = db.query(EvolutionCandidate).one()
    if graph_conflict:
        ir = copy.deepcopy(candidate.ir)
        ir["changes"][0]["manifest"]["graph_conflict"] = True
        candidate.ir = ir
    candidate.status, candidate.risk_tier = status, risk
    db.commit()
    return candidate.candidate_id


def _relation_row(relation_id, *, source="项目A", predicate="depends_on", target="系统B", weight=1.0, seen=3, last_seen=None):
    return {
        "relation_id": relation_id,
        "source": source,
        "predicate": predicate,
        "relationship": "依赖",
        "target": target,
        "confidence": 0.9,
        "seen_count": seen,
        "weight": weight,
        "last_seen_at": (last_seen or datetime.now(timezone.utc)).isoformat(),
    }


# ── Pack：内容寻址、分层边界 ──────────────────────────────────────────────────


def test_same_evidence_resolves_to_the_same_pack_id():
    views = [_view(f"e{i}") for i in range(3)]
    pack_a = resolve_capability_pack(views=views, scope={"level": "workspace"})
    pack_b = resolve_capability_pack(views=views, scope={"level": "workspace"})
    assert pack_a.pack_id == pack_b.pack_id and pack_a.content_hash() == pack_b.content_hash()
    changed = resolve_capability_pack(views=views + [_view("e9")], scope={"level": "workspace"})
    assert changed.pack_id != pack_a.pack_id


def test_cross_tenant_episodes_are_dropped_by_the_resolver():
    pack = resolve_capability_pack(views=[_view("mine"), _view("theirs", tenant="other-tenant")], scope={"level": "workspace"})
    assert [e["episode_id"] for e in pack.episodes] == ["mine"]


def test_graph_evidence_carries_relation_id_and_a_bounded_role():
    pack = resolve_capability_pack(views=[_view("e1", relations=[_REL])], scope={"level": "workspace"})
    relation = pack.graph_context[0]
    assert (relation["relation_id"], relation["role"]) == ("grel_dep1", EC.ROLE_DEPENDENCY)
    assert pack.validate() == []


@pytest.mark.parametrize(
    ("pack_kwargs", "expected_prefix"),
    [
        pytest.param({"graph_context": [{"relation_id": "grel_x", "role": "step"}]}, "graph_role_not_allowed", id="step_role_impossible"),
        pytest.param({"profile_policy_refs": [{"policy": "p", "content": "用户喜欢深色模式"}]}, "profile_raw_content_in_pack", id="raw_l1_content"),
    ],
)
def test_pack_validation_rejects_boundary_violations(pack_kwargs, expected_prefix):
    pack = EC.CapabilityEvidencePackV2(**pack_kwargs)
    assert any(v.startswith(expected_prefix) for v in pack.validate())


def test_functional_predicate_with_two_targets_is_a_conflict():
    pack = EC.CapabilityEvidencePackV2(
        graph_context=[
            {"relation_id": "r1", "role": "dependency", "source": "项目A", "predicate": "depends_on", "target": "系统B"},
            {"relation_id": "r2", "role": "dependency", "source": "项目A", "predicate": "depends_on", "target": "系统C"},
        ]
    )
    conflicts = pack.graph_conflicts()
    assert conflicts and conflicts[0]["source"] == "项目A"
    assert EC.build_manifest(pack, scope_level="workspace", risk_tier="high")["graph_conflict"] is True


# ── Manifest：L3 只进边界 ────────────────────────────────────────────────────


def test_manifest_routes_each_graph_role_to_its_boundary_only():
    pack = EC.CapabilityEvidencePackV2(
        graph_context=[
            {"relation_id": "r1", "role": "dependency", "source": "项目A", "predicate": "depends_on", "target": "系统B"},
            {"relation_id": "r2", "role": "exclusion", "source": "规则R", "predicate": "related_to", "target": "场景S"},
            {"relation_id": "r3", "role": "applicability", "source": "项目A", "predicate": "related_to", "target": "周报"},
        ],
        required_tools=["tool_a"],
    )
    manifest = EC.build_manifest(pack, scope_level="workspace", risk_tier="high")
    assert [d["relation_id"] for d in manifest["dependencies"]] == ["r1"]
    assert [e["relation_id"] for e in manifest["excludes_when"]] == ["r2"]
    assert [a["relation_id"] for a in manifest["applies_when"]] == ["r3"]
    assert set(manifest["required_graph_relations"]) == {"r1", "r2", "r3"}
    assert "steps" not in manifest


# ── 强制校验 ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("mutate_pack", "document_tools", "body", "expected_prefix"),
    [
        pytest.param(None, ["tool_a", "delete_everything"], "## 不适用范围\n无\n", "tool_not_in_evidence", id="tool_outside_evidence"),
        pytest.param(None, ["tool_a"], "## 步骤\n1. 使用 api_key: sk-abcdefghijklmnop1234 调用\n", "secret_material_in_body", id="secret_in_body"),
        pytest.param(
            lambda p: p.graph_context[0].update({"source": "项目A", "relationship": "依赖", "target": "系统B"}),
            ["tool_a"],
            "## 步骤\n1. 执行 项目A 依赖 系统B\n",
            "graph_relation_written_as_step",
            id="graph_fact_in_steps",
        ),
        pytest.param(
            lambda p: (
                p.graph_context.append({"relation_id": "r-ex", "role": "exclusion", "source": "规则R", "predicate": "related_to", "target": "场景S"}),
                p.procedures.append({"ref": {"external_id": "mref-1"}, "rule": "按旧口径处理", "applies_to": "场景S"}),
            ),
            [],
            "",
            "l2_l3_contradiction",
            id="l2_l3_contradiction",
        ),
    ],
)
def test_candidate_structure_validation_rejects_violations(mutate_pack, document_tools, body, expected_prefix):
    pack, manifest = _pack_and_manifest()
    if mutate_pack is not None:
        mutate_pack(pack)
        manifest = EC.build_manifest(pack, scope_level="workspace", risk_tier="high")
    violations = EC.validate_candidate_structure(
        pack=pack, manifest=manifest, document_tools=document_tools, body=body, scope_level="workspace"
    )
    assert any(v.startswith(expected_prefix) for v in violations)


# ── 统一引擎（入库） ─────────────────────────────────────────────────────────


def test_engine_persists_candidate_pack_credit_and_manifest(db, monkeypatch):
    monkeypatch.setattr(skill_gen_module, "generate_skill_document", _fake_generate)
    outcome = create_skill_candidate(_spec(), credit=_CREDIT, run_async=asyncio.run)
    assert outcome["status"] == STATUS_CREATED, outcome
    candidate = db.query(EvolutionCandidate).one()
    assert candidate.evidence_pack_id == outcome["pack_id"]
    change = candidate.ir["changes"][0]
    assert change["manifest"]["evidence_pack_id"] == outcome["pack_id"]
    assert change["document"]["display_name"] == "项目进展核查"
    assert db.query(EvolutionEvidencePack).one().pack_hash == outcome["pack_hash"]
    assert candidate.credit_decision["decision_id"] == db.query(EvolutionCreditDecision).one().decision_id


def test_engine_is_idempotent_for_identical_evidence(db, monkeypatch):
    monkeypatch.setattr(skill_gen_module, "generate_skill_document", _fake_generate)
    first = create_skill_candidate(_spec(), credit=_CREDIT, run_async=asyncio.run)
    second = create_skill_candidate(_spec(), credit=_CREDIT, run_async=asyncio.run)
    assert first["candidate_id"] == second["candidate_id"]
    assert db.query(EvolutionCandidate).count() == 1 and db.query(EvolutionEvidencePack).count() == 1


def test_engine_refuses_a_document_that_widens_tool_authority(db, monkeypatch):
    async def widened(**kwargs):
        return (
            {"skill_id": kwargs["skill_id"], "display_name": "x", "description": "y", "content": "## 不适用范围\n无\n", "allowed_tools": ["tool_a", "rm_rf"]},
            DraftResult(ok=True, attempts=1),
        )

    monkeypatch.setattr(skill_gen_module, "generate_skill_document", widened)
    outcome = create_skill_candidate(_spec(), credit=_CREDIT, run_async=asyncio.run)
    assert (outcome["status"], outcome["code"]) == (STATUS_REJECTED, "structure_violation")
    assert db.query(EvolutionCandidate).count() == 0


# ── 激活：manifest 落盘、血缘落账、冲突闸门 ───────────────────────────────────


def test_materialisation_writes_the_manifest_and_the_lineage(db, monkeypatch):
    candidate_id = _materialisable_candidate(db, monkeypatch)
    result = activation_module.materialise_skill_candidate(candidate_id, approver="admin")

    manifest = load_manifest(db.query(AdminSkill).one().extra_files)
    assert manifest is not None and manifest["evidence_pack_id"].startswith("pack_")
    assert [d["relation_id"] for d in manifest["dependencies"]] == ["grel_dep1"]

    links = db.query(EvolutionPromotionLink).all()
    assert {REL_CONSTRAINED_BY, REL_VALIDATED_BY, REL_COMPILED_FROM} <= {link.relation for link in links}
    assert result["lineage_links"] == len(links)
    assert [l for l in links if l.relation == REL_CONSTRAINED_BY][0].source_id == "grel_dep1"


def test_a_graph_conflicted_candidate_cannot_activate_directly(db, monkeypatch):
    candidate_id = _materialisable_candidate(db, monkeypatch, graph_conflict=True, risk="low")
    with pytest.raises(activation_types_module.ActivationError) as excinfo:
        activation_module.materialise_skill_candidate(candidate_id, approver="admin")
    assert excinfo.value.code == "graph_conflict_requires_review"


def test_a_graph_conflicted_candidate_may_still_enter_shadow(db, monkeypatch):
    candidate_id = _materialisable_candidate(db, monkeypatch, graph_conflict=True, risk="medium")
    result = activation_module.materialise_skill_candidate(candidate_id, approver="admin")
    assert (result["stage"], result["exposed_to"]) == ("shadow", "nobody (shadow)")


# ── 运行时适用性 ─────────────────────────────────────────────────────────────


def test_manifest_excludes_and_declared_task_types_are_enforced():
    manifest = {"applies_when": [{"task_type": "finance"}], "excludes_when": [{"task_type": "legal"}]}
    assert manifest_permits(manifest, task_type="finance")[0] is True
    assert manifest_permits(manifest, task_type="legal")[0] is False
    assert manifest_permits(manifest, task_type="hr")[0] is False
    assert manifest_permits(manifest)[0] is True
    assert manifest_permits(None, task_type="legal")[0] is True


def test_an_inactive_graph_dependency_withholds_the_skill():
    manifest = {"dependencies": [{"relation_id": "grel_dep1"}]}
    ok, reason = manifest_permits(manifest, relation_active=lambda rid: False)
    assert ok is False and "dependency_inactive" in reason
    assert manifest_permits(manifest, relation_active=lambda rid: None)[0] is True


def test_exposure_withholds_an_evolved_skill_outside_its_manifest(db):
    db.add_all(
        [
            AdminSkill(
                skill_id="evo-fin",
                skill_content="x",
                display_name="x",
                description="x",
                extra_files={"evolution_manifest.json": '{"excludes_when": [{"task_type": "legal"}]}'},
            ),
            EvolutionRelease(
                release_id="rel-1",
                candidate_id="cand-1",
                target_kind="skill",
                target_asset_id="evo-fin",
                stage="active",
                traffic_percent=100,
                scope_filter={},
                guardrails={},
            ),
        ]
    )
    db.commit()
    assert filter_skill_ids(["evo-fin"], user_id="u1", db=db) == ["evo-fin"]
    assert filter_skill_ids(["evo-fin"], user_id="u1", task_type="legal", db=db) == []
    assert filter_skill_ids(["evo-fin"], user_id="u1", task_type="finance", db=db) == ["evo-fin"]


# ── graph_scan ───────────────────────────────────────────────────────────────


def test_an_observed_relation_is_reinforced_automatically():
    ops = GS.scan_graph_relations([_relation_row("r1")], observed_relation_ids={"r1": 2})
    reinforce = [op for op in ops if op.operation == GS.OP_REINFORCE]
    assert reinforce and reinforce[0].auto is True and reinforce[0].payload["weight"] == pytest.approx(1.0)


def test_a_stale_relation_is_down_weighted_never_deleted():
    old = datetime.now(timezone.utc) - timedelta(days=120)
    ops = GS.scan_graph_relations([_relation_row("r1", last_seen=old)])
    assert [op.operation for op in ops] == [OP_REWEIGHT_RELATION]
    assert ops[0].auto is True and ops[0].payload["weight"] == pytest.approx(0.5)


def test_a_floored_stale_relation_becomes_a_manual_deactivation_proposal():
    old = datetime.now(timezone.utc) - timedelta(days=120)
    ops = GS.scan_graph_relations([_relation_row("r1", weight=0.2, last_seen=old)])
    assert [op.operation for op in ops] == [GS.OP_DEACTIVATE] and ops[0].auto is False


def test_contradictions_are_flagged_for_humans_not_resolved_by_majority():
    ops = GS.scan_graph_relations([_relation_row("r1", target="系统B"), _relation_row("r2", target="系统C")])
    flags = [op for op in ops if op.operation == GS.OP_FLAG_CONTRADICTION]
    assert flags and flags[0].auto is False and sorted(flags[0].payload["targets"]) == ["系统B", "系统C"]


def test_a_clearly_superseded_relation_is_proposed_not_applied():
    old = datetime.now(timezone.utc) - timedelta(days=200)
    ops = GS.scan_graph_relations([_relation_row("r-old", target="旧系统", seen=2, last_seen=old), _relation_row("r-new", target="新系统", seen=5)])
    supersedes = [op for op in ops if op.operation == OP_SUPERSEDE_RELATION]
    assert supersedes and supersedes[0].auto is False and supersedes[0].payload["superseded_by"] == "r-new"


def test_repeatedly_mentioned_missing_entities_are_suggested():
    ops = GS.scan_graph_relations([_relation_row("r1")], entity_mentions={"新中台": 4, "系统B": 9})
    assert [op.payload["entity"] for op in ops if op.operation == GS.OP_SUGGEST_MISSING] == ["新中台"]


def test_apply_never_writes_manual_operations(monkeypatch):
    calls = []

    def fake_update(relation_id, *, scope_user_id, weight=None, active=None):
        calls.append((relation_id, weight, active))
        return True

    monkeypatch.setattr(graph_module, "update_relation_state", fake_update)
    ops = [
        GS.GraphOp(operation=GS.OP_REINFORCE, relation_id="r1", payload={"weight": 0.9}),
        GS.GraphOp(operation=GS.OP_FLAG_CONTRADICTION, relation_id="r2"),
        GS.GraphOp(operation=OP_SUPERSEDE_RELATION, relation_id="r3"),
    ]
    outcome = GS.apply_graph_ops(ops, scope_user_id="u1")
    assert [c[0] for c in calls] == ["r1"] and len(outcome["manual"]) == 2


# ── 血缘账本 ─────────────────────────────────────────────────────────────────


def test_lineage_edges_are_idempotent(db):
    edge = ("memory", "mref-1", REL_COMPILED_FROM, "skill", "evo-x@1.0.0")
    assert len(LN.record_links([edge])) == 1 and len(LN.record_links([edge])) == 1
    assert db.query(EvolutionPromotionLink).count() == 1


def test_unknown_link_relations_are_refused(db):
    assert LN.record_links([("memory", "mref-1", "made_up_edge", "skill", "evo-x@1.0.0")]) == []
    assert db.query(EvolutionPromotionLink).count() == 0
