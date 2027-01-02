"""End to end: from episodes to candidates, applied memory ops, rollback and live profiles."""

import pytest

from core.capabilities.skills.store import write as skill_store
from core.foundation.db.models import AdminSkill
from core.foundation.db.models.evolution import (
    EvolutionAgentProfile,
    EvolutionCandidate,
    EvolutionEpisode,
    EvolutionMemoryOp,
    EvolutionRelease,
    EvolutionTraceEvent,
)
from core.evolution.assessment import similarity as S
from core.evolution.constants import OP_MERGE
from core.evolution.cycle import engines, episode_views
from core.evolution.release import skill_release
from core.evolution.release import undo
from core.evolution.evidence import trace_assembler as TA
from core.evolution.release import memory_ops as MA
from core.evolution.cycle.candidates import skill as skill_gen
from core.evolution.release.memory_ops import MemoryOp
from core.evolution.drafting.skill import DraftResult
from core.evolution.profiles import agent_profile, profile_selection
from core.memory.constants import OP_REWEIGHT
from core.memory.recall.weights import invalidate, load_overlay


def _weights(user="u1"):
    invalidate()
    return load_overlay(user, "default")[0]


# The intent engine reaches the candidate table


def _run_intent_engine(db, monkeypatch, generate):
    for i in range(4):
        db.add(
            EvolutionEpisode(
                episode_id=f"ep{i}",
                message_id=f"m-ep{i}",
                chat_id=f"chat{i}",
                user_id="u1",
                tenant_id="default",
                task_type="finance",
                privacy_class="tenant",
                objective_preview="帮我看下宁德时代这家公司的财务风险",
                quality_score=0.9,
                outcome={"verdict": "success"},
            )
        )
        for seq, tool in enumerate((f"tool{i}", "export"), start=1):
            db.add(
                EvolutionTraceEvent(
                    event_id=f"ep{i}-t{seq}",
                    episode_id=f"ep{i}",
                    message_id=f"m-ep{i}",
                    seq=seq,
                    event_type="tool.called",
                    payload={"tool_name": tool, "status": "success"},
                )
            )
    db.commit()
    monkeypatch.setattr(S, "embed_texts", lambda texts: None)
    monkeypatch.setattr(skill_gen, "generate_skill_document", generate)
    views = episode_views.load_episode_views(limit=50)
    assert len(views) == 4
    engines.run_fleet_engines(views, dry_run=False)
    return db.query(EvolutionCandidate).all()


def test_a_recurring_intent_becomes_a_row_in_the_candidate_table(db, monkeypatch):
    async def generate(**kwargs):
        document = {
            "skill_id": kwargs["skill_id"],
            "display_name": "财务风险核查",
            "description": "评估单一上市公司的财务风险时使用",
            "content": "---\nname: x\n---\n\n## 不适用范围\n无\n\n## 步骤\n1. 核验主体\n",
            "allowed_tools": ["tool0", "export"],
        }
        return document, DraftResult(ok=True, attempts=1)

    (row,) = _run_intent_engine(db, monkeypatch, generate)
    assert row.proposer == "intent_engine"
    assert row.ir["changes"][0]["document"]["display_name"] == "财务风险核查"


def test_a_skill_that_cannot_be_written_produces_no_candidate(db, monkeypatch):
    async def generate(**_kwargs):
        return None, DraftResult(ok=False, violations=["contains_code_block"], attempts=2)

    assert _run_intent_engine(db, monkeypatch, generate) == []


# The memory engine reaches the store


def _apply(op):
    return MA.apply_memory_ops([op], candidate_id="cand-1", user_id="u1", approver="admin")


def test_an_approved_reweight_applies_once_and_can_be_reverted(db):
    op = MemoryOp(
        operation=OP_REWEIGHT, memory_ref="m", before={"weight": 1.0}, after={"weight": 0.5}
    )
    assert len(_apply(op)["applied"]) == 1
    _apply(op)
    assert _weights() == {"m": 0.5}
    assert db.query(EvolutionMemoryOp).count() == 1
    MA.revert_memory_ops(candidate_id="cand-1")
    invalidate()
    assert load_overlay("u1", "default") == ({}, set())


def test_a_merge_supersedes_rather_than_deletes(db):
    _apply(MemoryOp(operation=OP_MERGE, memory_ref="dup", after={"superseded_by": "keep"}))
    assert load_overlay("u1", "default")[1] == {"dup"}
    row = db.query(EvolutionMemoryOp).one()
    assert row.status == "applied" and row.before_state is not None


def test_an_operation_with_no_executor_is_refused_not_silently_reported(db):
    outcome = _apply(MemoryOp(operation="delete", memory_ref="m"))
    assert outcome["applied"] == []
    assert outcome["refused"][0]["reason"] == "no_executor_for_operation"


def test_a_skill_compiled_from_several_peoples_memories_demotes_each_store(db):
    for owner, ref in (("u1", "mref-a"), ("u2", "mref-b")):
        MA.demote_promoted_memories(
            candidate_id="cand-fleet", user_id=owner, memory_refs=[ref], skill_id="evo-fin"
        )
    assert _weights("u1") == {"mref-a": MA._PROMOTION_WEIGHT}
    assert _weights("u2") == {"mref-b": MA._PROMOTION_WEIGHT}
    MA.revert_memory_ops(candidate_id="cand-fleet")
    assert _weights("u1") == {} and _weights("u2") == {}


# Rolling a release back undoes everything it did


def _candidate(candidate_id, **values):
    return EvolutionCandidate(
        candidate_id=candidate_id,
        target_kind="skill",
        target_asset_id="evo-fin",
        ir={"changes": []},
        change_checksum=candidate_id,
        evidence_refs=[],
        **values,
    )


@pytest.fixture
def released(db, monkeypatch):
    """A canary release of evo-fin with a demoted memory and a dependent profile."""
    refreshes = []
    monkeypatch.setattr(
        skill_store, "changed", lambda deleted=(): refreshes.append(list(deleted))
    )

    def seed(guardrails):
        db.add_all(
            [
                _candidate("cand-9", operation="new", status="active"),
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
                EvolutionAgentProfile(
                    profile_id="prof-1", payload={"skill_ids": ["evo-fin"]}, is_active=True
                ),
            ]
        )
        db.commit()
        MA.demote_promoted_memories(
            candidate_id="cand-9", user_id="u1", memory_refs=["mref-a"], skill_id="evo-fin"
        )
        assert _weights() == {"mref-a": MA._PROMOTION_WEIGHT}
        return refreshes

    return seed


def test_rollback_disables_a_new_skill_and_everything_that_depended_on_it(db, released):
    refreshes = released({})
    outcome = undo.undo_release("rel-9", actor="admin", reason="指标崩了")
    assert _weights() == {}
    assert outcome["restored_memory_ops"], outcome
    assert outcome["invalidated_profiles"] == ["prof-1"]
    assert refreshes == [[]]
    db.expire_all()
    assert db.query(AdminSkill).one().is_enabled is False
    assert db.query(EvolutionAgentProfile).one().is_active is False


def test_rollback_to_a_prior_version_keeps_dependent_profiles(db, released):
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
    released({"previous": previous})
    outcome = undo.undo_release("rel-9", actor="admin", reason="人工回滚")
    assert _weights() == {}
    assert outcome["restored_previous"] is True and outcome["invalidated_profiles"] == []
    db.expire_all()
    row = db.query(AdminSkill).one()
    assert row.is_enabled is True and row.skill_content == "old"
    assert db.query(EvolutionAgentProfile).one().is_active is True


def test_retiring_a_skill_disables_it_and_refreshes_skill_caches(db, released):
    refreshes = released({})
    db.add(
        _candidate("cand-retire", operation="deprecate", status="replay_passed", proposer="engine")
    )
    db.commit()
    skill_release.retire_skill_candidate("cand-retire", approver="admin")
    assert refreshes == [[]]
    db.expire_all()
    assert db.get(AdminSkill, "evo-fin").is_enabled is False


# Orchestration governs the next run


def _seed_profile(db, profile_id, **values):
    profile = agent_profile.builtin_profile()
    profile.profile_id = profile_id
    for name, value in values.items():
        setattr(profile, name, value)
    db.add(
        EvolutionAgentProfile(
            profile_id=profile_id,
            version="v1",
            task_types=list(profile.task_types),
            scope=dict(profile.scope),
            payload=profile.to_dict(),
            is_active=True,
        )
    )
    db.commit()


@pytest.mark.parametrize(
    ("scope", "matching", "other"),
    [
        pytest.param({}, {"task_type": "finance"}, {"task_type": "chat"}, id="task_type"),
        pytest.param(
            {"tenant_id": "acme"},
            {"task_type": "finance", "tenant_id": "acme"},
            {"task_type": "finance", "tenant_id": "other"},
            id="tenant_isolation",
        ),
    ],
)
def test_published_profile_governs_matching_runs_only(db, scope, matching, other):
    _seed_profile(db, "finance", task_types=["finance"], scope=scope, max_react_turns=12)
    assert profile_selection.load_active_profile(**matching).max_react_turns == 12
    assert profile_selection.load_active_profile(**other).profile_id == "builtin"


def test_an_unreadable_profile_store_degrades_to_the_builtin(db, monkeypatch):
    def db_down():
        raise RuntimeError("db down")

    monkeypatch.setattr("core.foundation.db.engine.SessionLocal", db_down)
    assert profile_selection.load_active_profile(task_type="finance").profile_id == "builtin"


def test_a_stored_profile_that_no_longer_validates_is_not_applied(db):
    _seed_profile(db, "broken", budget_multiplier=99.0)
    assert profile_selection.load_active_profile(task_type="chat").profile_id == "builtin"


@pytest.mark.parametrize(
    ("path", "skill_id"),
    [
        ("/workspace/skills/evo-fin/SKILL.md", "evo-fin"),
        ("/app/storage/sandbox_skills/officecli-docx/SKILL.md", "officecli-docx"),
        ("/workspace/report.md", ""),
    ],
)
def test_a_skill_open_is_recovered_from_the_tool_log(path, skill_id):
    assert TA.skill_id_from_path(path) == skill_id
