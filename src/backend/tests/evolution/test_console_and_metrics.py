"""Console serialisation and cycle metrics that never invent a trend."""

from datetime import datetime, timedelta, timezone

import pytest

from core.foundation.db.models.evolution import (
    EvolutionCandidate,
    EvolutionEpisode,
    EvolutionRelease,
    EvolutionTraceEvent,
)
from core.evolution.assessment import metrics as M
from core.evolution.release.console_view import (
    candidate_to_dict,
    episode_to_dict,
    release_to_dict,
)


def _episode(index, **values):
    return EvolutionEpisode(
        episode_id=f"ep-{index}",
        message_id=f"m-{index}",
        task_type="chat",
        quality_score=0.9,
        bundle_partial=False,
        created_at=datetime.now(timezone.utc) - timedelta(days=1),
        **{"backfilled": False, **values},
    )


def test_cycles_are_reported_only_where_there_is_data(db):
    assert M.compute_cycle(db, index=0) is None
    db.add_all([_episode(i) for i in range(6)])
    db.commit()
    (cycle,) = M.recent_cycles(db, limit=6)
    assert cycle["episodes"] == 6
    # No skill events at all means unknown, not "zero reuse".
    assert cycle["skill_reuse_rate"] is None


def test_skill_reuse_uses_both_selected_and_rejected(db):
    for i in range(6):
        db.add(_episode(i))
        db.add(
            EvolutionTraceEvent(
                event_id=f"e-{i}",
                episode_id=f"ep-{i}",
                message_id=f"m-{i}",
                seq=1,
                event_type="skill.selected",
                payload={"selected": ["a"], "rejected": ["b", "c"]},
            )
        )
    db.commit()
    cycle = M.compute_cycle(db, index=0)
    assert cycle["skill_reuse_rate"] == pytest.approx(1 / 3, abs=1e-4)


@pytest.mark.parametrize(("backfilled", "eligible"), [(False, True), (True, False)])
def test_replay_eligibility_is_surfaced_for_the_console(db, backfilled, eligible):
    row = _episode(1, backfilled=backfilled, asset_bundle_id="bundle_x")
    db.add(row)
    db.commit()
    assert episode_to_dict(row)["replay_eligible"] is eligible


@pytest.mark.parametrize(
    ("hypothesis", "why"),
    [
        # What was observed leads; the category is the fallback.
        ("8 个工具一次都没被用过", "8 个工具一次都没被用过"),
        ("", "出现稳定重复的工具子序列"),
    ],
)
def test_candidate_summary_leads_with_why_not_with_the_ir(db, hypothesis, why):
    row = EvolutionCandidate(
        candidate_id="c1",
        target_kind="skill",
        target_asset_id="a1",
        operation="new",
        ir={"changes": []},
        change_checksum="x",
        hypothesis=hypothesis,
        credit_decision={
            "explanation": "出现稳定重复的工具子序列",
            "selected": "skill",
            "confidence": 0.81,
        },
    )
    db.add(row)
    db.commit()
    summary = candidate_to_dict(row)
    assert (summary["why"], summary["attributed_to"]) == (why, "skill")
    assert "ir" not in summary
    assert "ir" in candidate_to_dict(row, full=True)


def test_release_row_exposes_its_rollback_target(db):
    row = EvolutionRelease(
        release_id="r1",
        candidate_id="c1",
        target_kind="skill",
        target_asset_id="a1",
        stage="canary",
        traffic_percent=25,
        rollback_version_id="v1",
    )
    db.add(row)
    db.commit()
    payload = release_to_dict(row)
    assert (payload["rollback_version_id"], payload["traffic_percent"]) == ("v1", 25)
