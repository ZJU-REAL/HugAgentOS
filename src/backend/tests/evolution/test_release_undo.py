"""Undoing a release restores what it replaced, in order, whatever kind of asset it changed."""

from datetime import timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from core.foundation.db.models import AdminSkill, AdminSkillVersion, EvolutionMemoryOp, UserAgent
from core.foundation.db.models.evolution import EvolutionAgentProfile, EvolutionCandidate, EvolutionRelease
from core.evolution.cycle import usage_evidence
from core.evolution.release import policy as activation_policy
from core.evolution.release import profile_release
from core.evolution.release.activation import materialise_skill_candidate
from core.evolution.release.policy import ActivationError
from core.evolution.release.stages import in_canary_bucket
from core.evolution.release.skill_release import advance_skill_release, retire_skill_candidate
from core.evolution.release.undo import undo_release
from core.evolution.release.exposure import exposure_state, filter_skill_ids
from core.evolution.release.memory_ops import apply_memory_candidate
from core.foundation.infra.time import utc_now

_USERS = [f"u{i}" for i in range(200)]


@pytest.fixture(autouse=True)
def quiet_caches(monkeypatch):
    monkeypatch.setattr("core.capabilities.skills.store.write.changed", lambda deleted=(): None)
    monkeypatch.setattr(profile_release, "_enabled_base_tools", lambda: ["a", "b"])


@pytest.fixture
def world(db):
    return World(db)


class World:
    def __init__(self, db):
        self.db = db

    def candidate(self, candidate_id, change=None, *, asset="x", kind="skill", operation="new", risk="low", status="replay_passed"):
        self.db.add(
            EvolutionCandidate(
                candidate_id=candidate_id, target_kind=kind, target_asset_id=asset, operation=operation,
                ir={"scope": {"level": "workspace"}, "changes": [change or {}]}, change_checksum=candidate_id,
                evidence_refs=[], status=status, risk_tier=risk, proposer="engine",
            )
        )
        self.db.commit()
        return candidate_id

    def skill(self, candidate_id, tools, **values):
        return self.candidate(candidate_id, {"tool_sequence": tools}, asset="auto-x", **values)

    def later(self):
        """Let the cooldown pass."""
        for release in self.db.query(EvolutionRelease).populate_existing():
            for column in ("created_at", "stage_started_at", "exposed_at"):
                if (value := getattr(release, column)) is not None:
                    setattr(release, column, value - timedelta(days=1))
        self.db.commit()

    def live(self, candidate_id, tools):
        result = materialise_skill_candidate(self.skill(candidate_id, tools), approver="admin")
        self.later()
        return result["release_id"]

    def tools_of(self, user="u1", ids=("evo-x",)):
        """The tools of the skill version this user gets, or None."""
        self.db.expire_all()
        served = filter_skill_ids(list(ids), user_id=user, db=self.db)
        rows = [self.db.get(AdminSkill, sid) for sid in served]
        return rows[0].allowed_tools if rows and rows[0].is_enabled else None

    def get(self, model, key):
        self.db.expire_all()
        return self.db.get(model, key)


def _refused(code, call, *args, **kwargs):
    with pytest.raises(ActivationError) as exc:
        call(*args, **kwargs)
    assert exc.value.code == code


def _undo(release_id):
    return undo_release(release_id, actor="admin", reason="bad")


# Skills


def test_undoing_an_upgrade_brings_the_previous_version_back_for_everyone(world):
    world.live("c1", ["a", "b"])
    second = world.live("c2", ["a", "b", "c"])
    assert world.tools_of() == ["a", "b", "c"]
    assert _undo(second)["restored_previous"] is True
    assert world.tools_of() == ["a", "b"]
    assert world.get(EvolutionCandidate, "c2").status == "rolled_back"


def test_undoing_the_first_release_leaves_nothing_visible(world):
    first = world.live("c1", ["a", "b"])
    assert _undo(first)["restored_previous"] is False
    assert world.tools_of() is None


def test_releases_are_undone_newest_first_and_once(world):
    first, second = world.live("c1", ["a", "b"]), world.live("c2", ["a", "c"])
    _refused("newer_release_exists", _undo, first)
    assert world.tools_of() == ["a", "c"]
    _undo(second)
    _refused("illegal_transition", _undo, second)
    _undo(first)
    assert world.tools_of() is None


def test_an_upgrade_under_trial_leaves_the_live_version_to_everyone_else(world):
    world.live("c1", ["a", "b"])
    trial = materialise_skill_candidate(world.skill("c2", ["a", "d"], risk="medium"), approver="admin")
    release_id = trial["release_id"]
    assert (trial["skill_id"], trial["stage"]) == ("evo-x", "shadow")
    assert {tuple(world.tools_of(u)) for u in _USERS} == {("a", "b")}

    advance_skill_release(release_id, actor="admin")
    in_trial = {u for u in _USERS if in_canary_bucket(release_id=release_id, subject_id=u, traffic_percent=5)}
    assert in_trial and len(in_trial) < len(_USERS)
    both = ("evo-x", "evo-x-next")  # the enabled list names both rows
    for ids in (("evo-x",), both):
        assert {u for u in _USERS if world.tools_of(u, ids) == ["a", "d"]} == in_trial
        assert all(world.tools_of(u, ids) == ["a", "b"] for u in set(_USERS) - in_trial)
    assert all(len(filter_skill_ids(both, user_id=u, db=world.db)) == 1 for u in _USERS)
    assert exposure_state(world.db, "evo-x")["exposed_to"] == "5% of users in scope"

    advance_skill_release(release_id, actor="admin")
    advance_skill_release(release_id, actor="admin")
    assert advance_skill_release(release_id, actor="admin")["stage"] == "active"
    assert {tuple(world.tools_of(u)) for u in _USERS} == {("a", "d")}
    row = world.get(AdminSkill, "evo-x")
    assert "name: evo-x\n" in row.skill_content
    assert world.get(AdminSkill, "evo-x-next") is None

    _undo(release_id)
    assert world.tools_of() == ["a", "b"]


def test_undoing_a_trial_touches_only_the_trial(world):
    world.live("c1", ["a", "b"])
    release_id = materialise_skill_candidate(world.skill("c2", ["a", "d"], risk="medium"), approver="admin")["release_id"]
    advance_skill_release(release_id, actor="admin")
    versions = world.db.query(AdminSkillVersion).filter_by(skill_id="evo-x").count()
    _undo(release_id)
    assert {tuple(world.tools_of(u)) for u in _USERS} == {("a", "b")}
    assert world.get(AdminSkill, "evo-x-next") is None
    assert world.db.query(AdminSkillVersion).filter_by(skill_id="evo-x").count() == versions


def test_a_breached_guardrail_undoes_the_trial(world):
    world.live("c1", ["a", "b"])
    release_id = materialise_skill_candidate(world.skill("c2", ["a", "d"], risk="medium"), approver="admin")["release_id"]
    outcome = advance_skill_release(
        release_id, actor="admin", observed_metrics={"failure_rate": 0.5}, guardrail_thresholds={"failure_rate": 0.1}
    )
    assert outcome["stage"] == "rolled_back"
    assert world.get(EvolutionRelease, release_id).rollback_kind == "guardrail"
    assert world.tools_of() == ["a", "b"]


@pytest.mark.parametrize("enabled", [True, False])
def test_undoing_a_retirement_restores_the_skill_its_profiles_and_its_memories(world, enabled):
    world.live("c1", ["a", "b"])
    world.get(AdminSkill, "evo-x").is_enabled = enabled
    world.db.add(EvolutionAgentProfile(profile_id="p", payload={"skill_ids": ["evo-x"]}, is_active=True))
    world.db.add(
        EvolutionMemoryOp(op_id="op", candidate_id="c1", user_id="u1", operation="reweight", memory_ref="m", status="applied")
    )
    world.db.commit()
    retired = retire_skill_candidate(world.candidate("r", asset="evo-x", operation="deprecate"), approver="admin")
    assert world.tools_of() is None
    assert world.get(EvolutionAgentProfile, "p").is_active is False
    assert world.get(EvolutionMemoryOp, "op").status == "reverted"
    _undo(retired["release_id"])
    assert world.tools_of() == (["a", "b"] if enabled else None)
    assert world.get(EvolutionAgentProfile, "p").is_active is True
    assert world.get(EvolutionMemoryOp, "op").status == "applied"


def test_a_retired_skill_is_not_ramped_until_the_retirement_is_undone(world):
    release_id = materialise_skill_candidate(world.skill("c1", ["a", "b"], risk="medium"), approver="admin")["release_id"]
    retired = retire_skill_candidate(world.candidate("r", asset="evo-x", operation="deprecate"), approver="admin")
    _refused("newer_release_exists", advance_skill_release, release_id, actor="admin")
    _undo(retired["release_id"])
    assert advance_skill_release(release_id, actor="admin")["stage"] == "canary"


def test_undoing_ones_own_activation_leaves_the_candidate_to_others(world):
    world.skill("c1", ["a", "b"], status="draft")
    mine = materialise_skill_candidate("c1", approver="user:u1", force=True, owner_user_id="u1")
    _undo(mine["release_id"])
    assert world.get(EvolutionCandidate, "c1").status == "draft"
    assert materialise_skill_candidate("c1", approver="user:u2", force=True, owner_user_id="u2")["stage"] == "active"


# Profiles and sub-agents


def _profile(world, candidate_id, profile_id="p", **payload):
    profile = {"profile_id": profile_id, "version": "v1", "task_types": ["finance"], **payload}
    world.candidate(candidate_id, {"profile": profile}, asset=profile_id, kind="agent_profile")
    result = profile_release.materialise_profile_candidate(candidate_id, approver="admin")
    world.later()
    return result["release_id"]


def test_undoing_a_profile_restores_its_previous_version(world):
    _profile(world, "c1", max_react_turns=10)
    second = _profile(world, "c2", max_react_turns=20, version="v2")
    assert _undo(second)["restored_previous"] is True
    row = world.get(EvolutionAgentProfile, "p")
    assert (row.is_active, row.version, row.payload["max_react_turns"], row.candidate_id) == (True, "v1", 10, "c1")


def test_undoing_a_new_profile_stops_it_and_returns_the_one_it_displaced(world):
    _profile(world, "c1", "old")
    second = _profile(world, "c2", "new")
    assert world.get(EvolutionAgentProfile, "old").is_active is False
    _undo(second)
    assert world.get(EvolutionAgentProfile, "new").is_active is False
    assert world.get(EvolutionAgentProfile, "old").is_active is True


def test_an_undo_does_not_bring_back_a_profile_that_was_replaced_since(world):
    _profile(world, "c1", "first")
    second = _profile(world, "c2", "second")
    _profile(world, "c3", "third")
    _undo(second)
    active = world.db.query(EvolutionAgentProfile.profile_id).filter_by(is_active=True).all()
    assert active == [("third",)]


def test_undoing_a_subagent_switches_it_off(world):
    world.candidate("c1", {"agent_id": "helper", "responsibility": "x"}, asset="helper", kind="subagent")
    release_id = profile_release.materialise_subagent_candidate("c1", approver="admin")["release_id"]
    world.get(UserAgent, "helper").is_enabled = True
    world.db.commit()
    _undo(release_id)
    assert world.get(UserAgent, "helper").is_enabled is False


# Who may be released, and when


@pytest.mark.parametrize("status", ["rejected", "rolled_back", "retired"])
def test_a_closed_candidate_cannot_be_released(world, status):
    world.skill("s", ["a", "b"], status=status)
    world.candidate("r", operation="deprecate", status=status)
    world.candidate("p", {"profile": {"profile_id": "p"}}, kind="agent_profile", status=status)
    world.candidate("g", {"agent_id": "g"}, kind="subagent", status=status)
    world.candidate("m", kind="memory", operation="reweight", status=status)
    _refused("candidate_closed", materialise_skill_candidate, "s", approver="admin", force=True)
    _refused("candidate_closed", retire_skill_candidate, "r", approver="admin")
    _refused("candidate_closed", profile_release.materialise_profile_candidate, "p", approver="admin")
    _refused("candidate_closed", profile_release.materialise_subagent_candidate, "g", approver="admin")
    _refused("candidate_closed", apply_memory_candidate, "m", approver="admin")
    assert world.db.query(EvolutionRelease).count() == 0


def test_activating_twice_makes_one_release(world):
    world.live("c1", ["a", "b"])
    _refused("already_released", materialise_skill_candidate, "c1", approver="admin")
    _profile(world, "p1")
    _refused("already_released", profile_release.materialise_profile_candidate, "p1", approver="admin")


def test_the_database_allows_one_release_in_flight_per_asset(world, monkeypatch):
    materialise_skill_candidate(world.skill("c1", ["a", "b"], risk="medium"), approver="admin")
    world.skill("c2", ["a", "c"], risk="medium")
    _refused("release_in_flight", materialise_skill_candidate, "c2", approver="admin")
    # Another process that has not seen the first release yet.
    monkeypatch.setattr(activation_policy, "check_releasable", lambda *_a: None)
    _refused("release_in_flight", materialise_skill_candidate, "c2", approver="admin")
    world.db.add(
        EvolutionRelease(release_id="r", candidate_id="c", target_kind="skill", target_asset_id="evo-x", stage="canary")
    )
    with pytest.raises(IntegrityError):
        world.db.commit()
    world.db.rollback()


def test_a_ramp_step_is_refused_when_the_release_has_moved(world):
    release_id = materialise_skill_candidate(world.skill("c1", ["a", "b"], risk="medium"), approver="admin")["release_id"]
    seen = {"actor": "admin", "expected_stage": "shadow", "expected_traffic": 0}
    assert advance_skill_release(release_id, **seen)["traffic_percent"] == 5
    _refused("release_moved", advance_skill_release, release_id, **seen)
    assert world.get(EvolutionRelease, release_id).traffic_percent == 5


def test_the_cooldown_starts_when_a_skill_goes_live_not_when_its_trial_began(world):
    release_id = materialise_skill_candidate(world.skill("c1", ["a", "b"], risk="medium"), approver="admin")["release_id"]
    world.later()
    for _ in range(4):
        advance_skill_release(release_id, actor="admin")
    world.candidate("c2", {"tool_sequence": ["a", "c"]}, asset="auto-y")
    _refused("pace_limited", materialise_skill_candidate, "c2", approver="admin")


def test_one_users_own_activation_does_not_start_the_cooldown(world):
    materialise_skill_candidate(world.skill("c1", ["a", "b"]), approver="user:u1", owner_user_id="u1")
    world.candidate("c2", {"tool_sequence": ["a", "c"]}, asset="auto-y")
    assert materialise_skill_candidate("c2", approver="admin")["stage"] == "active"


# What a trial is measured on


def _views(users, created_at):
    return [{"user_id": u, "created_at": created_at, "verdict": "success"} for u in users]


def test_uplift_ignores_conversations_from_before_the_current_share(world):
    release_id = materialise_skill_candidate(world.skill("c1", ["a", "b"], risk="medium"), approver="admin")["release_id"]
    advance_skill_release(release_id, actor="admin")
    before = _views(_USERS, utc_now())
    advance_skill_release(release_id, actor="admin")
    assert usage_evidence.uplift_from_canary(before) == {"evo-x": None}
    assert usage_evidence.uplift_from_canary(_views(_USERS, utc_now())) == {"evo-x": 0.0}


def test_exposure_counts_from_the_first_user_reached(world):
    release_id = materialise_skill_candidate(world.skill("c1", ["a", "b"], risk="medium"), approver="admin")["release_id"]
    world.later()
    days = lambda: usage_evidence.exposure_days_of(["evo-x", "hand"])  # noqa: E731
    assert days() == {"evo-x": 0.0, "hand": float("inf")}
    assert usage_evidence.recent_activations() == []
    advance_skill_release(release_id, actor="admin")
    world.later()
    advance_skill_release(release_id, actor="admin")
    assert days()["evo-x"] == pytest.approx(1, abs=0.01)


def test_use_of_an_upgrade_under_trial_counts_for_its_skill(world):
    view = {
        "skill_sequence": ["evo-x-next"], "verdict": "success",
        "skills_opened": [{"skill_id": "evo-x-next", "tools_after_open": []}],
    }
    assert {k: v["opens"] for k, v in usage_evidence.skill_usage_from_views([view]).items()} == {"evo-x": 1}


# Memory candidates


@pytest.mark.parametrize(
    "operation",
    [{"operation": "delete", "memory_ref": "m"}, {"operation": "reweight", "memory_ref": "m", "after": {}}],
    ids=["no_executor", "no_weight"],
)
def test_a_memory_candidate_that_changes_nothing_is_not_marked_live(world, operation):
    world.candidate("m", {"user_id": "u1", "operations": [operation]}, kind="memory", operation="reweight")
    _refused("no_operation_applied", apply_memory_candidate, "m", approver="admin")
    assert world.get(EvolutionCandidate, "m").status == "replay_passed"


def test_a_failed_memory_write_leaves_the_candidate_pending(world, monkeypatch):
    operation = {"operation": "reweight", "memory_ref": "m", "after": {"weight": 0.5}}
    world.candidate("m", {"user_id": "u1", "operations": [operation]}, kind="memory", operation="reweight")
    with monkeypatch.context() as patch:
        patch.setattr("core.evolution.release.memory_ops._op_id", lambda *_a: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            apply_memory_candidate("m", approver="admin")
    assert world.get(EvolutionCandidate, "m").status == "replay_passed"
    assert len(apply_memory_candidate("m", approver="admin")["applied"]) == 1
    assert world.get(EvolutionCandidate, "m").status == "active"
