"""The layered-evidence skill compiler: pack and manifest boundaries, persistence, activation."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from core.db.models import AdminSkill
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
from core.evolution.cycle import activation as activation_module
from core.evolution.cycle.activation_types import ActivationError
from core.evolution.evidence import evidence_contract as EC
from core.evolution.evidence import evidence_resolver
from core.evolution.evidence import lineage as LN
from core.evolution.evidence.evidence_resolver import resolve_capability_pack
from core.evolution.evidence.exposure import filter_skill_ids
from core.evolution.generators import graph_scan as GS
from core.evolution.generators import skill_gen as skill_gen_module
from core.evolution.generators.graph_scan import OP_REWEIGHT_RELATION, OP_SUPERSEDE_RELATION
from core.evolution.generators.skill_candidate_engine import (
    SkillCandidateSpec,
    create_skill_candidate,
)
from core.evolution.generators.skill_evidence import DraftResult
from core.memory import graph as graph_module

_REL = {
    "relation_id": "grel_dep1",
    "content_hash": "hash-dep1",
    "source": "项目A",
    "predicate": "depends_on",
    "relationship": "依赖",
    "target": "系统B",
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


def _view(episode_id, *, tenant="default", relations=()):
    return {
        "episode_id": episode_id,
        "chat_id": f"c-{episode_id}",
        "user_id": "u1",
        "tenant_id": tenant,
        "verdict": "success",
        "task_type": "finance",
        "tool_sequence": ["tool_a", "tool_b"],
        "objective": "查一下项目A的进展",
        "graph_relations": list(relations),
        "graph_refs": [r["content_hash"] for r in relations],
    }


def _related_views():
    return [_view(f"e{i}", relations=[_REL]) for i in range(3)]


def _graph_fact(relation_id, role, source="项目A", predicate="depends_on", target="系统B"):
    return {
        "relation_id": relation_id,
        "role": role,
        "source": source,
        "predicate": predicate,
        "target": target,
    }


def _manifest(pack):
    return EC.build_manifest(pack, scope_level="workspace", risk_tier="high")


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


def _compile(views=None, risk_tier="medium"):
    spec = SkillCandidateSpec(
        asset_id="auto-intent-abc",
        proposer="intent_engine",
        hypothesis="同一意图反复出现",
        views=views or _related_views(),
        procedures=[
            {"ref": "mref-1", "user_id": "u1", "rule": "先核验主体", "why": "口径要求"}
        ],
        write_document=True,
        risk_tier=risk_tier,
    )
    credit = {"selected": "skill", "confidence": 0.8, "may_produce_candidate": True}
    return create_skill_candidate(spec, credit=credit, run_async=asyncio.run)


def _replayed_candidate(db, monkeypatch, *, graph_conflict=False, risk="medium"):
    monkeypatch.setattr(skill_gen_module, "generate_skill_document", _fake_generate)
    # Entity text normally comes from the ref-shadow store, looked up by content hash.
    monkeypatch.setattr(
        evidence_resolver,
        "_relation_display",
        lambda relation, **_kw: {k: relation[k] for k in ("source", "relationship", "target")},
    )
    views = _related_views()
    if graph_conflict:
        other = {**_REL, "relation_id": "grel_dep2", "content_hash": "hash-dep2", "target": "系统C"}
        views.append(_view("e-conflict", relations=[other]))
    assert _compile(views, risk)["status"] == STATUS_CREATED
    candidate = db.query(EvolutionCandidate).one()
    manifest = candidate.ir["changes"][0]["manifest"]
    assert bool(manifest.get("graph_conflict")) is graph_conflict
    candidate.status = "replay_passed"
    db.commit()
    return candidate.candidate_id


def _relation_row(relation_id, *, target="系统B", weight=1.0, seen=3, age_days=0):
    return {
        "relation_id": relation_id,
        "source": "项目A",
        "predicate": "depends_on",
        "relationship": "依赖",
        "target": target,
        "confidence": 0.9,
        "seen_count": seen,
        "weight": weight,
        "last_seen_at": (datetime.now(timezone.utc) - timedelta(days=age_days)).isoformat(),
    }


# Pack：内容寻址、分层边界


def test_cross_tenant_episodes_are_dropped_by_the_resolver():
    views = [_view("mine"), _view("theirs", tenant="other-tenant")]
    pack = resolve_capability_pack(views=views, scope={"level": "workspace"})
    assert [e["episode_id"] for e in pack.episodes] == ["mine"]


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


# Manifest：L3 只进边界


def test_manifest_routes_each_graph_role_to_its_boundary_only():
    pack = EC.CapabilityEvidencePackV2(
        graph_context=[
            _graph_fact("r1", "dependency"),
            _graph_fact("r2", "exclusion", "规则R", "related_to", "场景S"),
            _graph_fact("r3", "applicability", "项目A", "related_to", "周报"),
        ],
        required_tools=["tool_a"],
    )
    manifest = _manifest(pack)
    for boundary, relation_id in (
        ("dependencies", "r1"),
        ("excludes_when", "r2"),
        ("applies_when", "r3"),
    ):
        assert [item["relation_id"] for item in manifest[boundary]] == [relation_id]
    assert set(manifest["required_graph_relations"]) == {"r1", "r2", "r3"}
    assert "steps" not in manifest


# 强制校验


@pytest.mark.parametrize(
    ("mutate_pack", "document_tools", "body", "expected_prefix"),
    [
        pytest.param(None, ["tool_a", "delete_everything"], "## 不适用范围\n无\n", "tool_not_in_evidence", id="tool_outside_evidence"),
        pytest.param(None, ["tool_a"], "## 步骤\n1. 使用 api_key: sk-abcdefghijklmnop1234 调用\n", "secret_material_in_body", id="secret_in_body"),
        pytest.param(
            lambda p: p.graph_context[0].update(
                {"source": "项目A", "relationship": "依赖", "target": "系统B"}
            ),
            ["tool_a"],
            "## 步骤\n1. 执行 项目A 依赖 系统B\n",
            "graph_relation_written_as_step",
            id="graph_fact_in_steps",
        ),
        pytest.param(
            lambda p: (
                p.graph_context.append(
                    _graph_fact("r-ex", "exclusion", "规则R", "related_to", "场景S")
                ),
                p.procedures.append(
                    {
                        "ref": {"external_id": "mref-1"},
                        "rule": "按旧口径处理",
                        "applies_to": "场景S",
                    }
                ),
            ),
            [],
            "",
            "l2_l3_contradiction",
            id="l2_l3_contradiction",
        ),
    ],
)
def test_candidate_structure_validation_rejects_violations(
    mutate_pack, document_tools, body, expected_prefix
):
    pack = resolve_capability_pack(views=_related_views(), scope={"level": "workspace"})
    if mutate_pack is not None:
        mutate_pack(pack)
    violations = EC.validate_candidate_structure(
        pack=pack,
        manifest=_manifest(pack),
        document_tools=document_tools,
        body=body,
        scope_level="workspace",
    )
    assert any(v.startswith(expected_prefix) for v in violations)


# 统一引擎（入库）


def test_engine_persists_one_candidate_with_its_pack_and_credit(db, monkeypatch):
    monkeypatch.setattr(skill_gen_module, "generate_skill_document", _fake_generate)
    outcome = _compile()
    assert outcome["status"] == STATUS_CREATED, outcome
    # Identical evidence resolves to the same candidate and the same pack.
    assert _compile()["candidate_id"] == outcome["candidate_id"]
    candidate = db.query(EvolutionCandidate).one()
    assert candidate.evidence_pack_id == outcome["pack_id"]
    change = candidate.ir["changes"][0]
    assert change["manifest"]["evidence_pack_id"] == outcome["pack_id"]
    assert change["document"]["display_name"] == "项目进展核查"
    assert db.query(EvolutionEvidencePack).one().pack_hash == outcome["pack_hash"]
    decision_ids = {row.decision_id for row in db.query(EvolutionCreditDecision)}
    assert candidate.credit_decision["decision_id"] in decision_ids


def test_engine_refuses_a_document_that_widens_tool_authority(db, monkeypatch):
    async def widened(**kwargs):
        document, result = await _fake_generate(**kwargs)
        return {**document, "allowed_tools": ["tool_a", "rm_rf"]}, result

    monkeypatch.setattr(skill_gen_module, "generate_skill_document", widened)
    outcome = _compile()
    assert (outcome["status"], outcome["code"]) == (STATUS_REJECTED, "structure_violation")
    assert db.query(EvolutionCandidate).count() == 0


# 激活：manifest 落盘、血缘落账、冲突闸门


def test_materialisation_writes_the_manifest_and_the_lineage(db, monkeypatch):
    candidate_id = _replayed_candidate(db, monkeypatch)
    result = activation_module.materialise_skill_candidate(candidate_id, approver="admin")

    manifest = load_manifest(db.query(AdminSkill).one().extra_files)
    assert manifest is not None and manifest["evidence_pack_id"].startswith("pack_")
    assert [d["relation_id"] for d in manifest["dependencies"]] == ["grel_dep1"]

    links = db.query(EvolutionPromotionLink).all()
    by_relation = {link.relation: link.source_id for link in links}
    assert {REL_VALIDATED_BY, REL_COMPILED_FROM} <= set(by_relation)
    assert by_relation[REL_CONSTRAINED_BY] == "grel_dep1"
    assert result["lineage_links"] == len(links)


def test_a_graph_conflicted_candidate_may_enter_shadow_but_not_go_live(db, monkeypatch):
    candidate_id = _replayed_candidate(db, monkeypatch, graph_conflict=True, risk="medium")
    result = activation_module.materialise_skill_candidate(candidate_id, approver="admin")
    assert (result["stage"], result["exposed_to"]) == ("shadow", "nobody (shadow)")


def test_a_low_risk_graph_conflict_still_requires_review(db, monkeypatch):
    candidate_id = _replayed_candidate(db, monkeypatch, graph_conflict=True, risk="low")
    with pytest.raises(ActivationError) as excinfo:
        activation_module.materialise_skill_candidate(candidate_id, approver="admin")
    assert excinfo.value.code == "graph_conflict_requires_review"


# 运行时适用性


@pytest.mark.parametrize(
    ("task_type", "permitted"), [("finance", True), ("legal", False), ("hr", False), (None, True)]
)
def test_manifest_excludes_and_declared_task_types_are_enforced(task_type, permitted):
    manifest = {
        "applies_when": [{"task_type": "finance"}],
        "excludes_when": [{"task_type": "legal"}],
    }
    subject = {"task_type": task_type} if task_type else {}
    assert manifest_permits(manifest, **subject)[0] is permitted
    assert manifest_permits(None, **subject)[0] is True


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


# graph_scan


@pytest.mark.parametrize(
    ("rows", "observed", "operation", "auto", "payload"),
    [
        pytest.param(
            [_relation_row("r1")], {"r1": 2}, GS.OP_REINFORCE, True, {"weight": 1.0}, id="observed"
        ),
        pytest.param(
            [_relation_row("r1", age_days=120)],
            {},
            OP_REWEIGHT_RELATION,
            True,
            {"weight": 0.5},
            id="stale_is_down_weighted",
        ),
        pytest.param(
            [_relation_row("r1", weight=0.2, age_days=120)],
            {},
            GS.OP_DEACTIVATE,
            False,
            {},
            id="stale_at_the_floor",
        ),
        pytest.param(
            [_relation_row("r1"), _relation_row("r2", target="系统C")],
            {},
            GS.OP_FLAG_CONTRADICTION,
            False,
            {},
            id="contradiction",
        ),
        pytest.param(
            [
                _relation_row("r-old", target="旧系统", seen=2, age_days=200),
                _relation_row("r-new", target="新系统", seen=5),
            ],
            {},
            OP_SUPERSEDE_RELATION,
            False,
            {},
            id="superseded",
        ),
    ],
)
def test_graph_scan_automates_weights_and_leaves_the_rest_to_humans(
    rows, observed, operation, auto, payload
):
    ops = GS.scan_graph_relations(rows, observed_relation_ids=observed)
    op = next(op for op in ops if op.operation == operation)
    assert op.auto is auto
    if operation == OP_SUPERSEDE_RELATION:
        assert op.payload["superseded_by"] == "r-new"
    if operation == GS.OP_FLAG_CONTRADICTION:
        assert sorted(op.payload["targets"]) == ["系统B", "系统C"]
    assert {key: op.payload[key] for key in payload} == pytest.approx(payload)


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


# 血缘账本


def test_lineage_edges_are_idempotent(db):
    edge = ("memory", "mref-1", REL_COMPILED_FROM, "skill", "evo-x@1.0.0")
    assert len(LN.record_links([edge])) == 1 and len(LN.record_links([edge])) == 1
    assert db.query(EvolutionPromotionLink).count() == 1
