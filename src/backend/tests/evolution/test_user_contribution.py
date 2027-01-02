"""Per-user participation: one switch, enforced in mining, visible to its owner."""

import pytest
from core.evolution import prefs
from core.evolution.constants import PRIVACY_PRIVATE, PRIVACY_TENANT
from core.evolution.cycle import episode_views
from core.evolution.release import personal_review
from core.foundation.db.models import UserShadow
from core.foundation.db.models.evolution import EvolutionCandidate, EvolutionEpisode


@pytest.mark.parametrize(
    ("metadata", "enabled"),
    [
        ({"evolution_prefs": {"enabled": True}}, True),
        ({"evolution_prefs": {"enabled": False}}, False),
        # Consent-first: never enabled means contributing nothing.
        ({}, False),
        (None, False),
        # A stale value from the two-switch era.
        ({"evolution_contribution_enabled": True}, False),
    ],
)
def test_participation_follows_the_single_evolution_switch(db, monkeypatch, metadata, enabled):
    db.add(UserShadow(user_id="u", user_center_id="u", username="u", extra_data=metadata))
    db.commit()
    monkeypatch.setattr(prefs, "meta_has_capability", lambda *_a: True)
    privacy = PRIVACY_TENANT if enabled else PRIVACY_PRIVATE
    assert prefs.resolve_for_user("u") == {
        "evolution_contribution_enabled": enabled,
        "privacy_class": privacy,
    }


def test_missing_user_resolves_to_the_default_rather_than_failing():
    resolved = prefs.resolve_for_user("")
    assert (resolved["evolution_contribution_enabled"], resolved["privacy_class"]) == (
        False,
        PRIVACY_PRIVATE,
    )


def _episode(episode_id, user="u1", privacy=PRIVACY_TENANT):
    return EvolutionEpisode(
        episode_id=episode_id,
        message_id=f"m-{episode_id}",
        user_id=user,
        privacy_class=privacy,
        quality_score=0.9,
    )


def test_private_episodes_are_excluded_from_pattern_mining(db):
    """An opted-out user's traces must not feed cross-user learning."""
    db.add_all([_episode("pub-1"), _episode("priv-1", user="u2", privacy=PRIVACY_PRIVATE)])
    db.commit()
    views = episode_views.load_episode_views(limit=50)
    assert [v["episode_id"] for v in views] == ["pub-1"]


def _candidate(candidate_id, evidence):
    return EvolutionCandidate(
        candidate_id=candidate_id,
        target_kind="skill",
        target_asset_id=f"auto-{candidate_id}",
        operation="new",
        ir={},
        change_checksum=candidate_id,
        evidence_refs=evidence,
        status="draft",
    )


def test_summary_counts_episodes_and_claims_only_candidates_they_fed(db):
    db.add_all(
        [
            _episode("a"),
            _episode("b"),
            _episode("c", privacy=PRIVACY_PRIVATE),
            _candidate("c1", ["a", "other-1", "other-2"]),
            _candidate("c2", ["someone-else"]),
        ]
    )
    db.commit()
    summary = personal_review.summarise_contributions("u1")
    counts = ("episodes", "contributed_episodes", "private_episodes")
    assert [summary[key] for key in counts] == [3, 2, 1]
    (item,) = summary["candidates"]
    assert (item["your_episodes"], item["total_evidence"], item["status"]) == (1, 3, "draft")
    assert personal_review.summarise_contributions("nobody")["candidates"] == []


def test_summary_degrades_to_empty_rather_than_raising(monkeypatch):
    def db_down():
        raise RuntimeError("db down")

    monkeypatch.setattr(personal_review, "SessionLocal", db_down)
    summary = personal_review.summarise_contributions("u1")
    assert summary["episodes"] == 0 and summary["candidates"] == []
