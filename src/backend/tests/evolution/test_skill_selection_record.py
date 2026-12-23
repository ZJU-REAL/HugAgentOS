"""Skill selection evidence: rejected candidates are recorded with a reason."""

from core.capabilities.skills import selection_record as SR


def test_selection_records_ranks_and_why_the_rest_lost():
    selection = SR.build_selection(
        all_candidate_ids=["a", "b", "c", "d"],
        selected_ids=["d", "a", "a"],
        scores={"a": 0.9, "b": 0.4},
    )
    by_id = {c.skill_id: c for c in selection.candidates}
    assert selection.selected_ids == ["d", "a"]
    assert (by_id["d"].rank, by_id["a"].rank) == (1, 2)
    # "b" was scored but lost the ranking; "c" was never in contention.
    assert by_id["b"].reason == SR.REASON_RANKED_OUT
    assert by_id["c"].reason == SR.REASON_NOT_RELEVANT
    payload = selection.to_event_payload()
    assert payload["selected"] == ["d", "a"]
    assert sorted(payload["rejected"]) == ["b", "c"]
