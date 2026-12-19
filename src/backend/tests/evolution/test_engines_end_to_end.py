"""End to end: from episodes to a row in the candidate table."""

from core.capabilities.skills.store import write as skill_store
from core.db.models import AdminSkill
from core.db.models import AdminSkillVersion
from core.evolution.cycle import cycle_extras as X
from core.evolution.profiles import agent_profile as AP
from core.memory.weights import invalidate
from core.memory.weights import load_overlay
from sqlalchemy import create_engine

import pytest
from sqlalchemy.orm import sessionmaker

from core.db import capability_revision
from core.db.engine import Base
from core.db.models import ContentBlock
from core.db.models.evolution import (
    EvolutionAgentProfile,
    EvolutionCandidate,
    EvolutionEpisode,
    EvolutionMemoryOp,
    EvolutionRelease,
    EvolutionTraceEvent,
)
from core.evolution.assessment import similarity as S
from core.evolution.constants import OP_MERGE
from core.evolution.cycle import (
    episode_views as episode_views_module,
    graph_candidates as graph_candidates_module,
    skill_release as skill_release_module,
)
from core.evolution.evidence import trace_assembler as TA
from core.evolution.generators import memory_apply as MA, skill_gen as skill_gen_module
from core.evolution.generators.memory_ops import MemoryOp
from core.evolution.generators.skill_evidence import DraftResult
from core.evolution.profiles import (
    agent_profile as agent_profile_module,
    profile_selection as profile_selection_module,
)
from core.memory.constants import OP_REWEIGHT

_TABLES = [
    EvolutionEpisode.__table__,
    EvolutionTraceEvent.__table__,
    EvolutionCandidate.__table__,
    EvolutionRelease.__table__,
    EvolutionAgentProfile.__table__,
    EvolutionMemoryOp.__table__,
    # Profile writes move the capability revision kept here.
    ContentBlock.__table__,
]


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=_TABLES)
    factory = sessionmaker(bind=engine)
    from core.evolution.cycle import episode_views, candidate_records
    from core.evolution.profiles import profile_selection
    for module in (episode_views, candidate_records, MA, AP, X, profile_selection):
        if hasattr(module, "SessionLocal"): monkeypatch.setattr(module, "SessionLocal", factory)
    import core.db.engine as engine_mod
    import core.memory.weights as weights_mod

    monkeypatch.setattr(engine_mod, "SessionLocal", factory)
    monkeypatch.setattr(weights_mod.process_state(), 'cache', {})
    monkeypatch.setattr(profile_selection, "_ACTIVE", capability_revision.RevisionMemo())
    capability_revision._expire_observed()
    session = factory()
    yield session
    session.close()


def _episode(db, episode_id, *, user="u1", chat=None, objective="", tools=(), verdict="success"):
    db.add(
        EvolutionEpisode(
            episode_id=episode_id,
            message_id=f"m-{episode_id}",
            chat_id=chat or f"c-{episode_id}",
            user_id=user,
            tenant_id="default",
            task_type="finance",
            privacy_class="tenant",
            objective_preview=objective,
            quality_score=0.9 if verdict == "success" else 0.1,
            outcome={"verdict": verdict},
        )
    )
    for index, tool in enumerate(tools, start=1):
        db.add(
            EvolutionTraceEvent(
                event_id=f"{episode_id}-t{index}",
                episode_id=episode_id,
                message_id=f"m-{episode_id}",
                seq=index,
                event_type="tool.called",
                payload={"tool_name": tool, "status": "success"},
            )
        )
    db.commit()


def _seed_intent_episodes(db, extra_tool: bool = False):
    for i in range(4):
        tools = [f"tool{i}", "export"] if extra_tool else [f"tool{i}"]
        _episode(db, f"ep{i}", chat=f"chat{i}", objective="帮我看下宁德时代这家公司的财务风险", tools=tools)


def _seed_profile(db, profile_id: str, *, task_types=(), scope=None, max_react_turns=None, budget_multiplier=None):
    profile = agent_profile_module.builtin_profile()
    profile.profile_id = profile_id
    profile.task_types = list(task_types)
    if scope:
        profile.scope = dict(scope)
    if max_react_turns is not None:
        profile.max_react_turns = max_react_turns
    if budget_multiplier is not None:
        profile.budget_multiplier = budget_multiplier
    row = EvolutionAgentProfile(
        profile_id=profile_id,
        version="v1",
        task_types=list(task_types),
        scope=dict(scope or {}),
        payload=profile.to_dict(),
        is_active=True,
    )
    db.add(row)
    db.commit()
    return row


# ── The intent engine reaches the candidate table ────────────────────────────


def test_a_recurring_intent_becomes_a_row_in_the_candidate_table(db, monkeypatch):
    _seed_intent_episodes(db, extra_tool=True)
    monkeypatch.setattr(S, "_embed_all", lambda texts: None)

    async def fake_generate(**kwargs):
        return (
            {
                "skill_id": kwargs["skill_id"],
                "display_name": "财务风险核查",
                "description": "评估单一上市公司的财务风险时使用",
                "content": "---\nname: x\n---\n\n## 不适用范围\n无\n\n## 步骤\n1. 核验主体\n",
                "allowed_tools": ["tool0", "export"],
            },
            DraftResult(ok=True, attempts=1),
        )

    monkeypatch.setattr(skill_gen_module, "generate_skill_document", fake_generate)
    views = episode_views_module.load_episode_views(limit=50)
    assert len(views) == 4
    result = graph_candidates_module.run_other_engines(views, dry_run=False)
    rows = db.query(EvolutionCandidate).filter(EvolutionCandidate.proposer == "intent_engine").all()
    assert len(rows) == 1, result["engine_candidates"]
    assert rows[0].ir["changes"][0]["document"]["display_name"] == "财务风险核查"


def test_a_skill_compiled_from_several_peoples_memories_demotes_each_store(db):
    for owner, ref in (("u1", "mref-a"), ("u2", "mref-b")):
        MA.demote_promoted_memories(candidate_id="cand-fleet", user_id=owner, memory_refs=[ref], skill_id="evo-fin")
    invalidate()
    assert load_overlay("u1")[0] == {"mref-a": MA.PROMOTION_WEIGHT}
    assert load_overlay("u2")[0] == {"mref-b": MA.PROMOTION_WEIGHT}

    MA.revert_memory_ops(candidate_id="cand-fleet")
    assert load_overlay("u1")[0] == {} and load_overlay("u2")[0] == {}


def test_a_skill_that_cannot_be_written_produces_no_candidate(db, monkeypatch):
    _seed_intent_episodes(db)
    monkeypatch.setattr(S, "_embed_all", lambda texts: None)

    async def fails(**_kwargs):
        return None, DraftResult(ok=False, violations=["contains_code_block"], attempts=2)

    monkeypatch.setattr(skill_gen_module, "generate_skill_document", fails)
    graph_candidates_module.run_other_engines(episode_views_module.load_episode_views(limit=50), dry_run=False)
    assert db.query(EvolutionCandidate).count() == 0


# ── The memory engine reaches the store ──────────────────────────────────────


def test_an_approved_memory_op_actually_changes_retrieval(db):
    outcome = MA.apply_memory_ops(
        [MemoryOp(operation=OP_REWEIGHT, memory_ref="mref-noisy", reason="注入 6 次仅 1 次成功", before={"weight": 1.0}, after={"weight": 0.5})],
        candidate_id="cand-1",
        user_id="u1",
        approver="admin",
    )
    assert len(outcome["applied"]) == 1
    weights, superseded = load_overlay("u1", "default")
    assert weights["mref-noisy"] == 0.5 and not superseded


def test_applying_the_same_op_twice_does_not_stack(db):
    op = MemoryOp(operation=OP_REWEIGHT, memory_ref="m", before={"weight": 1.0}, after={"weight": 0.5})
    MA.apply_memory_ops([op], candidate_id="c", user_id="u1", approver="a")
    MA.apply_memory_ops([op], candidate_id="c", user_id="u1", approver="a")
    invalidate("u1", "default")
    assert load_overlay("u1", "default")[0]["m"] == 0.5
    assert db.query(EvolutionMemoryOp).count() == 1


def test_a_merge_supersedes_rather_than_deletes(db):
    MA.apply_memory_ops(
        [MemoryOp(operation=OP_MERGE, memory_ref="dup", after={"superseded_by": "keep"})],
        candidate_id="c",
        user_id="u1",
        approver="a",
    )
    assert load_overlay("u1", "default")[1] == {"dup"}
    row = db.query(EvolutionMemoryOp).one()
    assert row.status == "applied" and row.before_state is not None


def test_reverting_restores_the_previous_retrieval_behaviour(db):
    MA.apply_memory_ops(
        [MemoryOp(operation=OP_REWEIGHT, memory_ref="m", after={"weight": 0.5})],
        candidate_id="cand-x",
        user_id="u1",
        approver="a",
    )
    MA.revert_memory_ops(candidate_id="cand-x")
    assert load_overlay("u1", "default") == ({}, set())


def test_an_operation_with_no_executor_is_refused_not_silently_reported(db):
    outcome = MA.apply_memory_ops(
        [MemoryOp(operation="delete", memory_ref="m")], candidate_id="c", user_id="u1", approver="a"
    )
    assert outcome["applied"] == [] and outcome["refused"][0]["reason"] == "no_executor_for_operation"


# ── The promotion chain closes ───────────────────────────────────────────────


def test_promoting_a_memory_into_a_skill_demotes_the_source(db):
    MA.demote_promoted_memories(
        candidate_id="cand-9", user_id="u1", memory_refs=["mref-a", "mref-b"], skill_id="evo-fin"
    )
    assert load_overlay("u1", "default")[0] == {"mref-a": MA.PROMOTION_WEIGHT, "mref-b": MA.PROMOTION_WEIGHT}


def test_rolling_the_skill_back_restores_the_memories(db):
    MA.demote_promoted_memories(candidate_id="cand-9", user_id="u1", memory_refs=["mref-a"], skill_id="evo-fin")
    MA.revert_memory_ops(candidate_id="cand-9")
    assert load_overlay("u1", "default")[0] == {}


def _rollback_fixture(db, monkeypatch, *, guardrails):
    for model in (AdminSkill, AdminSkillVersion, ContentBlock):
        model.__table__.create(db.get_bind(), checkfirst=True)
    monkeypatch.setattr(skill_release_module, "SessionLocal", sessionmaker(bind=db.get_bind()))
    db.add_all(
        [
            EvolutionCandidate(
                candidate_id="cand-9",
                target_kind="skill",
                target_asset_id="evo-fin",
                operation="new",
                ir={"changes": []},
                change_checksum="cand-9",
                evidence_refs=[],
                status="active",
            ),
            AdminSkill(
                skill_id="evo-fin",
                skill_content="new",
                display_name="新版",
                description="新版",
                is_enabled=True,
                version="1.0.1",
            ),
            EvolutionRelease(
                release_id="rel-9",
                candidate_id="cand-9",
                target_kind="skill",
                target_asset_id="evo-fin",
                stage="canary",
                traffic_percent=5,
                scope_filter={},
                guardrails=guardrails,
                rollback_version_id="",
                approved_by="admin",
            ),
            EvolutionAgentProfile(profile_id="prof-1", payload={"skill_ids": ["evo-fin"]}, is_active=True),
        ]
    )
    db.commit()
    MA.demote_promoted_memories(candidate_id="cand-9", user_id="u1", memory_refs=["mref-a"], skill_id="evo-fin")
    return skill_release_module


def test_release_rollback_restores_demoted_memories_in_the_same_motion(db, monkeypatch):
    _rollback_fixture(db, monkeypatch, guardrails={})
    assert load_overlay("u1", "default")[0] == {"mref-a": MA.PROMOTION_WEIGHT}

    outcome = skill_release_module.rollback_skill_activation("rel-9", actor="admin", reason="canary 指标崩了")
    invalidate()
    assert load_overlay("u1", "default")[0] == {}
    assert outcome["restored_memory_ops"], outcome
    assert outcome["invalidated_profiles"] == ["prof-1"]
    db.expire_all()
    assert db.query(AdminSkill).one().is_enabled is False
    assert db.query(EvolutionAgentProfile).one().is_active is False


def test_release_rollback_to_a_prior_version_keeps_dependent_profiles(db, monkeypatch):
    previous = {
        "skill_content": "old",
        "display_name": "旧版",
        "description": "旧版",
        "version": "1.0.0",
        "tags": ["evolved"],
        "allowed_tools": ["a"],
        "extra_files": {},
        "is_enabled": True,
    }
    _rollback_fixture(db, monkeypatch, guardrails={"previous": previous})

    outcome = skill_release_module.rollback_skill_activation("rel-9", actor="admin", reason="人工回滚")
    invalidate()
    assert load_overlay("u1", "default")[0] == {}
    assert outcome["restored_previous"] is True and outcome["invalidated_profiles"] == []
    db.expire_all()
    row = db.query(AdminSkill).one()
    assert row.is_enabled is True and row.skill_content == "old"
    assert db.query(EvolutionAgentProfile).one().is_active is True


def _record_skill_refreshes(monkeypatch):
    calls = []
    monkeypatch.setattr(skill_store, "changed", lambda deleted=(): calls.append(list(deleted)))
    return calls


def test_release_rollback_refreshes_skill_caches(db, monkeypatch):
    calls = _record_skill_refreshes(monkeypatch)
    _rollback_fixture(db, monkeypatch, guardrails={})
    skill_release_module.rollback_skill_activation("rel-9", actor="admin", reason="人工回滚")
    assert calls == [[]]


def test_retiring_a_skill_refreshes_skill_caches(db, monkeypatch):
    calls = _record_skill_refreshes(monkeypatch)
    _rollback_fixture(db, monkeypatch, guardrails={})
    db.add(
        EvolutionCandidate(
            candidate_id="cand-retire",
            target_kind="skill",
            target_asset_id="evo-fin",
            operation="deprecate",
            ir={"changes": []},
            change_checksum="cand-retire",
            evidence_refs=[],
            status="replay_passed",
            proposer="engine",
        )
    )
    db.commit()
    skill_release_module.retire_skill_candidate("cand-retire", approver="admin")
    assert calls == [[]]
    db.expire_all()
    assert db.get(AdminSkill, "evo-fin").is_enabled is False


# ── Orchestration governs the next run ───────────────────────────────────────


@pytest.mark.parametrize(
    ("profile_id", "scope", "turns", "match_kw", "miss_kw"),
    [
        pytest.param("auto-finance", {}, 12, {"task_type": "finance"}, {"task_type": "chat"}, id="governs_matching_task_type"),
        pytest.param(
            "acme-finance",
            {"tenant_id": "acme"},
            7,
            {"task_type": "finance", "tenant_id": "acme"},
            {"task_type": "finance", "tenant_id": "other"},
            id="tenant_isolation",
        ),
    ],
)
def test_published_profile_governs_matching_runs_only(db, profile_id, scope, turns, match_kw, miss_kw):
    _seed_profile(db, profile_id, task_types=["finance"], scope=scope, max_react_turns=turns)
    assert profile_selection_module.load_active_profile(**match_kw).max_react_turns == turns
    assert profile_selection_module.load_active_profile(**miss_kw).profile_id == "builtin"


def test_a_deactivated_profile_stops_governing_immediately(db):
    row = _seed_profile(db, "auto-finance", task_types=["finance"], max_react_turns=12)
    assert profile_selection_module.load_active_profile(task_type="finance").profile_id == "auto-finance"
    row.is_active = False
    db.commit()
    assert profile_selection_module.load_active_profile(task_type="finance").profile_id == "builtin"


def test_a_stored_profile_that_no_longer_validates_is_not_applied(db):
    _seed_profile(db, "broken", budget_multiplier=99.0)
    assert profile_selection_module.load_active_profile(task_type="chat").profile_id == "builtin"


# ── Skill opens are recoverable from history ─────────────────────────────────


def test_a_skill_open_is_recovered_from_the_tool_log():
    assert TA.skill_id_from_path("/workspace/skills/evo-fin/SKILL.md") == "evo-fin"
    assert TA.skill_id_from_path("/app/storage/sandbox_skills/officecli-docx/SKILL.md") == "officecli-docx"
    assert TA.skill_id_from_path("/workspace/report.md") == ""
