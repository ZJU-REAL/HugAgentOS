"""Personal-scope candidate approval."""

import pytest

from core.db.models.evolution import EvolutionCandidate, EvolutionEpisode, EvolutionRelease
from core.evolution.constants import OWN_EVIDENCE_THRESHOLD
from core.evolution.cycle import activation as activation_module
from core.evolution.profiles import personal_review as personal_review_module


def _episodes(db, count: int, user: str = "alice", prefix: str = "e") -> list[str]:
    ids = [f"{prefix}{i}" for i in range(count)]
    for ep_id in ids:
        db.add(
            EvolutionEpisode(episode_id=ep_id, message_id=f"m-{ep_id}", user_id=user, privacy_class="tenant")
        )
    return ids


def _candidate(db, candidate_id, evidence, status="draft", risk_tier="low", **overrides):
    db.add(
        EvolutionCandidate(
            candidate_id=candidate_id,
            target_kind=overrides.pop("target_kind", "skill"),
            target_asset_id=f"auto-{candidate_id}",
            operation=overrides.pop("operation", "new"),
            ir=overrides.pop("ir", {"changes": [{"tool_sequence": ["a", "b"]}]}),
            change_checksum=candidate_id,
            evidence_refs=list(evidence),
            hypothesis="重复出现的工具子序列",
            status=status,
            risk_tier=risk_tier,
            **overrides,
        )
    )


def _personal_release(db, release_id, candidate_id, owner, stage="active"):
    db.add(
        EvolutionRelease(
            release_id=release_id,
            candidate_id=candidate_id,
            target_kind="skill",
            target_asset_id=f"evo-{candidate_id}-u{owner}",
            stage=stage,
            traffic_percent=0,
            scope_filter={"level": "workspace", "owner_user_id": owner},
            approved_by=f"user:{owner}",
        )
    )


# ── Scoping & queue eligibility ──────────────────────────────────────────────


def test_a_candidate_from_my_own_evidence_is_mine_to_approve(db):
    _candidate(db, "c1", _episodes(db, 5))
    db.commit()
    pending = personal_review_module.pending_for_user("alice")
    assert [c["candidate_id"] for c in pending] == ["c1"]
    assert pending[0]["own_share"] == 1.0


def test_the_threshold_is_explicit_not_incidental(db):
    _candidate(db, "c1", _episodes(db, 6, "alice", "mine") + _episodes(db, 4, "bob", "theirs"))
    db.commit()
    pending = personal_review_module.pending_for_user("alice")
    assert pending and pending[0]["own_share"] == pytest.approx(0.6)
    assert OWN_EVIDENCE_THRESHOLD == 0.6


@pytest.mark.parametrize(
    ("setup_fn", "viewer"),
    [
        pytest.param(
            lambda db: _candidate(db, "c1", _episodes(db, 1, "alice", "mine") + _episodes(db, 9, "bob", "theirs")),
            "alice",
            id="mostly_from_others",
        ),
        pytest.param(lambda db: _candidate(db, "c1", _episodes(db, 5, "bob")), "alice", id="another_users_candidate"),
        pytest.param(lambda db: _candidate(db, "c1", _episodes(db, 5), status="active"), "alice", id="already_released"),
        pytest.param(lambda db: _candidate(db, "c1", ["someone-else"]), "nobody", id="user_with_no_episodes"),
        pytest.param(lambda db: (_episodes(db, 1), _candidate(db, "c1", [])), "alice", id="candidates_without_evidence"),
        pytest.param(
            lambda db: _candidate(db, "m2", _episodes(db, 3), target_kind="memory", operation="deprecate"),
            "alice",
            id="memory_op_no_executor",
        ),
        pytest.param(lambda db: _candidate(db, "s2", _episodes(db, 3), risk_tier="medium"), "alice", id="medium_risk_draft"),
        pytest.param(lambda db: _candidate(db, "s4", _episodes(db, 3), operation="deprecate"), "alice", id="retirement_not_offered"),
        pytest.param(
            lambda db: _candidate(db, "p1", _episodes(db, 3), target_kind="agent_profile", operation="patch"),
            "alice",
            id="orchestration_profile_not_personal",
        ),
        pytest.param(
            lambda db: (_candidate(db, "c1", _episodes(db, 5)), _personal_release(db, "r1", "c1", "alice")),
            "alice",
            id="already_accepted_leaves_queue",
        ),
    ],
)
def test_ineligible_candidates_are_not_offered_in_personal_queue(db, setup_fn, viewer):
    setup_fn(db)
    db.commit()
    assert personal_review_module.pending_for_user(viewer) == []


# ── Approval enforcement & previews ──────────────────────────────────────────


def test_approving_someone_elses_candidate_is_refused(db):
    _candidate(db, "c1", _episodes(db, 1, "alice", "mine") + _episodes(db, 9, "bob", "theirs"))
    db.commit()
    with pytest.raises(PermissionError) as exc:
        personal_review_module.approve_for_user("c1", "alice")
    assert "管理员" in str(exc.value)


def test_the_pending_list_is_the_authorisation_source(db, monkeypatch):
    _candidate(db, "c1", _episodes(db, 5))
    db.commit()
    called = {}

    def fake_materialise(candidate_id, *, approver, force=False, owner_user_id=None):
        called.update(candidate_id=candidate_id, approver=approver, owner=owner_user_id)
        return {"skill_id": "evo-x", "tools": ["a", "b"]}

    monkeypatch.setattr(activation_module, "materialise_skill_candidate", fake_materialise)
    result = personal_review_module.approve_for_user("c1", "alice")
    assert (called["owner"], called["approver"], result["scope"]) == ("alice", "user:alice", "personal")


def test_the_tool_sequence_is_surfaced_so_approval_is_informed(db):
    _candidate(db, "c1", _episodes(db, 5))
    db.commit()
    assert personal_review_module.pending_for_user("alice")[0]["tool_sequence"] == ["a", "b"]


def test_sequence_only_skill_has_an_inspectable_change_preview(db):
    _candidate(db, "c1", _episodes(db, 5))
    db.commit()
    change = personal_review_module.pending_for_user("alice")[0]["change"]
    assert (change["type"], change["display_name"], change["steps"]) == (
        "skill_sequence",
        "固定调用顺序：a → b",
        ["a", "b"],
    )
    assert "`a`、`b`" in change["description"]


def test_legacy_single_tool_candidate_is_hidden_without_deleting_evidence(db):
    _candidate(db, "single", _episodes(db, 5), ir={"changes": [{"tool_sequence": ["view_text_file"]}]})
    db.commit()
    assert personal_review_module.pending_for_user("alice") == []
    assert db.get(EvolutionCandidate, "single") is not None


def test_a_memory_candidate_is_offered_as_a_memory_change_not_an_install(db):
    _candidate(
        db,
        "m1",
        _episodes(db, 3),
        target_kind="memory",
        operation="reweight",
        ir={"changes": [{"user_id": "alice", "operations": [{"operation": "reweight", "memory_ref": "ref-1", "after": {"weight": 1.5}}]}]},
    )
    db.commit()
    row = personal_review_module.pending_for_user("alice")[0]
    assert row["action"] == "apply_memory" and row["action_label"] != "为我启用"
    assert row["change"]["type"] == "memory_ops"


def test_a_replayed_medium_risk_skill_is_personally_approvable(db):
    _candidate(db, "s3", _episodes(db, 3), status="replay_passed", risk_tier="medium")
    db.commit()
    assert [c["candidate_id"] for c in personal_review_module.pending_for_user("alice")] == ["s3"]


def test_the_skill_body_is_shown_so_approval_is_a_decision(db):
    _candidate(
        db,
        "s5",
        _episodes(db, 3),
        ir={
            "changes": [
                {
                    "document": {
                        "display_name": "产业链梳理",
                        "description": "梳理上下游并逐环节找代表企业",
                        "allowed_tools": ["internet_search"],
                        "content": "## 不适用范围\n单家企业尽调不用本技能\n\n## 步骤\n1. 先拉环节划分",
                    }
                }
            ]
        },
    )
    db.commit()
    change = personal_review_module.pending_for_user("alice")[0]["change"]
    assert change["type"] == "skill_document"
    assert "## 步骤" in change["content"] and change["allowed_tools"] == ["internet_search"]


def test_my_acceptance_does_not_hide_the_candidate_from_others(db):
    _candidate(db, "ca", _episodes(db, 3, "alice", "a"))
    _candidate(db, "cb", _episodes(db, 3, "bob", "b"))
    _personal_release(db, "r1", "ca", "alice")
    db.commit()
    assert personal_review_module.pending_for_user("alice") == []
    assert [c["candidate_id"] for c in personal_review_module.pending_for_user("bob")] == ["cb"]


def test_a_rolled_back_personal_release_reoffers_the_candidate(db):
    _candidate(db, "c1", _episodes(db, 5))
    _personal_release(db, "r1", "c1", "alice", stage="rolled_back")
    db.commit()
    assert [c["candidate_id"] for c in personal_review_module.pending_for_user("alice")] == ["c1"]


def test_re_approving_an_accepted_candidate_is_refused_with_the_reason(db):
    _candidate(db, "c1", _episodes(db, 5))
    _personal_release(db, "r1", "c1", "alice")
    db.commit()
    with pytest.raises(PermissionError) as exc:
        personal_review_module.approve_for_user("c1", "alice")
    assert "已启用" in str(exc.value)
