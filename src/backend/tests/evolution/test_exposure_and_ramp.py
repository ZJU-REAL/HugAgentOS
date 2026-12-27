"""Which stage a self-authored skill enters at, and whom each release stage reaches."""

from types import SimpleNamespace

import pytest

from core.evolution.constants import ACTIVE, CANARY, DRAFT, REPLAY_PASSED, ROLLED_BACK, SHADOW
from core.evolution.cycle.activation_policy import entry_stage
from core.evolution.cycle.activation_types import ActivationError
from core.evolution.evidence.exposure import filter_skill_ids, visible_evolved_skill_ids


def _enter(risk_tier, status=REPLAY_PASSED, *, force=False, owner=None):
    candidate = SimpleNamespace(risk_tier=risk_tier, status=status, proposer="promotion_chain")
    return entry_stage(candidate, force=force, owner_user_id=owner)


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        pytest.param({"risk_tier": "high"}, (SHADOW, 0), id="high_risk_enters_shadow"),
        pytest.param({"risk_tier": "low"}, (ACTIVE, 100), id="low_risk_goes_live"),
        # One consenting user already bounds the blast radius; recorded as scoped, so
        # the release board does not report it as fleet-wide.
        pytest.param({"risk_tier": "high", "owner": "u1"}, (ACTIVE, 0), id="personal"),
        pytest.param(
            {"risk_tier": "low", "status": DRAFT, "force": True}, (ACTIVE, 100), id="low_forced"
        ),
    ],
)
def test_entry_stage_follows_the_risk_tier(candidate, expected):
    assert _enter(**candidate) == expected


@pytest.mark.parametrize(
    ("force", "code"),
    [(False, "verification_incomplete"), (True, "force_forbidden_for_risk")],
)
def test_replay_cannot_be_waived_for_a_high_risk_change(force, code):
    with pytest.raises(ActivationError) as exc:
        _enter("high", DRAFT, force=force)
    assert exc.value.code == code


class _FakeDB:
    """Stands in for the release query."""

    def __init__(self, *releases):
        self._releases = list(releases)

    def query(self, *_args):
        return self

    filter = order_by = query

    def all(self):
        return self._releases


def _visible(stage, traffic=0, scope=None, **subject):
    release = SimpleNamespace(
        release_id="rel_test",
        target_asset_id="evo-a",
        target_kind="skill",
        stage=stage,
        traffic_percent=traffic,
        scope_filter=scope or {},
        rollback_version_id="",
        trial_skill_id=None,
        created_at=None,
    )
    return visible_evolved_skill_ids(_FakeDB(release), ["evo-a"], **subject) == {"evo-a"}


@pytest.mark.parametrize(
    ("release", "subject", "visible"),
    [
        pytest.param((SHADOW,), {"user_id": "u1"}, False, id="shadow_reaches_nobody"),
        pytest.param((ACTIVE, 100), {"user_id": "u1"}, True, id="active_reaches_everyone"),
        pytest.param((ROLLED_BACK,), {"user_id": "u1"}, False, id="rolled_back"),
        pytest.param((ACTIVE, 0, {"owner_user_id": "u1"}), {"user_id": "u1"}, True, id="owner"),
        pytest.param(
            (ACTIVE, 0, {"owner_user_id": "u1"}), {"user_id": "u2"}, False, id="not_the_owner"
        ),
        pytest.param(
            (ACTIVE, 100, {"tenant_id": "acme"}),
            {"user_id": "u1", "tenant_id": "acme"},
            True,
            id="tenant",
        ),
        pytest.param(
            (ACTIVE, 100, {"tenant_id": "acme"}),
            {"user_id": "u1", "tenant_id": "other"},
            False,
            id="other_tenant",
        ),
    ],
)
def test_exposure_per_stage_and_scope(release, subject, visible):
    assert _visible(*release, **subject) is visible


def test_canary_reaches_a_small_stable_fraction():
    subjects = [f"user-{i}" for i in range(400)]
    hit = [s for s in subjects if _visible(CANARY, 5, user_id=s)]
    assert 0 < len(hit) < 80
    # A user does not flip between versions mid-ramp.
    assert all(_visible(CANARY, 5, user_id=s) for s in hit)


def test_only_evolved_skills_need_a_release():
    # Fail closed: an unvetted self-authored skill is withheld.
    assert visible_evolved_skill_ids(_FakeDB(), ["evo-a"], user_id="u1") == set()
    hand_authored = ["officecli-docx", "officecli-pptx"]
    assert filter_skill_ids(hand_authored, user_id="u1", db=_FakeDB()) == hand_authored
