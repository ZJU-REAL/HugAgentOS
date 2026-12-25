"""Multi-signal outcomes: no single judge decides, and unknown is not a guess."""

import pytest

from core.evolution.evidence.outcomes import SIG_FEEDBACK, SIG_TOOL_ERRORS, build_outcome


def test_denied_gate_overrides_a_thumbs_up():
    outcome = build_outcome(feedback_rating="like", ontology_denied=True)
    assert outcome.hard_failed is True
    assert (outcome.verdict, outcome.quality_score) == ("failed", 0.0)


@pytest.mark.parametrize(
    "contradiction",
    [
        {"artifacts_openable": False},
        {"user_report": {"disposition": "confirmed", "issue": "#42"}},
    ],
    ids=["broken_artifact", "confirmed_report"],
)
def test_hard_evidence_outweighs_a_like(contradiction):
    outcome = build_outcome(feedback_rating="like", **contradiction)
    assert outcome.quality_score < 0.5
    assert outcome.verdict != "success"


def test_confidence_grows_with_breadth_of_evidence():
    """A rating is cheap to forge, so alone it informs but does not decide."""
    rating = build_outcome(feedback_rating="like")
    opened = build_outcome(feedback_rating="like", artifacts_openable=True)
    broad = build_outcome(
        feedback_rating="like",
        plan_accepted=True,
        reviewer_verdict="pass",
        artifacts_openable=True,
        tool_call_count=10,
        tool_error_count=0,
    )
    assert rating.confidence < 0.5
    assert rating.confidence < opened.confidence < broad.confidence


def test_no_signals_yields_unknown_not_a_guess():
    outcome = build_outcome()
    assert (outcome.verdict, outcome.quality_score, outcome.confidence) == ("unknown", None, 0.0)


@pytest.mark.parametrize(
    ("better", "worse"),
    [
        (
            {"tool_call_count": 10, "tool_error_count": 0},
            {"tool_call_count": 10, "tool_error_count": 8},
        ),
        ({"reviewer_verdict": "revise"}, {"reviewer_verdict": "escalate"}),
    ],
    ids=["tool_errors", "reviewer_escalation"],
)
def test_worse_signals_lower_quality(better, worse):
    assert build_outcome(**better).quality_score > build_outcome(**worse).quality_score


def test_cost_and_latency_are_recorded_without_polluting_quality():
    cheap = build_outcome(artifacts_openable=True, cost_usd=0.01, latency_ms=900)
    dear = build_outcome(artifacts_openable=True, cost_usd=9.9, latency_ms=90000)
    assert cheap.quality_score == dear.quality_score
    assert (dear.cost_usd, dear.latency_ms) == (9.9, 90000)


def test_outcome_serialises_every_signal():
    outcome = build_outcome(feedback_rating="dislike", tool_call_count=3, tool_error_count=3)
    names = {signal["name"] for signal in outcome.to_dict()["signals"]}
    assert {SIG_FEEDBACK, SIG_TOOL_ERRORS} <= names


def test_backfill_ends_when_the_rest_cannot_be_assembled(monkeypatch):
    """Messages that never become Episodes come back in every batch; they must not keep it running."""
    from contextlib import nullcontext

    from core.evolution import backfill

    waiting = [(f"m{i}", "c1", None, i) for i in range(4)]
    selections = []

    def candidates(_db, *, since, until, limit):
        selections.append(1)
        assert len(selections) < 10
        return waiting[:limit]

    def assemble(*, message_id, **_kwargs):
        if message_id not in ("m0", "m1"):
            return None
        waiting[:] = [row for row in waiting if row[0] != message_id]
        return "ep_" + message_id

    monkeypatch.setattr(backfill, "SessionLocal", lambda: nullcontext(None))
    monkeypatch.setattr(backfill, "_candidate_messages", candidates)
    monkeypatch.setattr(backfill, "_users_for", lambda _db, _chats: {})
    monkeypatch.setattr(backfill, "_objective_for", lambda *_a: "")
    monkeypatch.setattr(backfill, "tool_rows_for", lambda *_a: [])
    monkeypatch.setattr(backfill, "assemble_episode", assemble)
    stats = backfill.backfill_episodes(batch_size=2)
    assert (stats["created"], stats["skipped"], stats["batches"]) == (2, 2, 2)
