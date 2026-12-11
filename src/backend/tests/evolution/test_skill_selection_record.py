"""GCE ticket 10 — skill selection evidence.

The point of this ticket is not the token saving; it is that "never selected"
and "selected but unhelpful" become distinguishable. Those two demand opposite
fixes — better routing versus a better skill — so skill attribution cannot start
until the record exists.
"""

from core.capabilities.skills import selection_record as SR


def test_rejected_candidates_are_recorded_with_a_reason():
    selection = SR.build_selection(
        all_candidate_ids=["a", "b", "c"], selected_ids=["a"], scores={"a": 0.9, "b": 0.4}
    )
    rejected = {c.skill_id: c for c in selection.candidates if not c.selected}
    assert set(rejected) == {"b", "c"}
    # "b" was scored but lost the ranking; "c" was never in contention. The
    # distinction is exactly the negative signal attribution needs.
    assert rejected["b"].reason == SR.REASON_RANKED_OUT
    assert rejected["c"].reason == SR.REASON_NOT_RELEVANT


def test_selected_candidates_carry_rank():
    selection = SR.build_selection(
        all_candidate_ids=["a", "b"], selected_ids=["b", "a"]
    )
    ranks = {c.skill_id: c.rank for c in selection.candidates if c.selected}
    assert ranks == {"b": 1, "a": 2}


def test_event_payload_surfaces_rejections_explicitly():
    payload = SR.build_selection(
        all_candidate_ids=["a", "b", "c"], selected_ids=["a"]
    ).to_event_payload()
    assert payload["selected"] == ["a"]
    assert sorted(payload["rejected"]) == ["b", "c"]


def test_duplicate_selections_are_collapsed():
    selection = SR.build_selection(all_candidate_ids=["a"], selected_ids=["a", "a"])
    assert selection.selected_ids == ["a"]
    assert len([c for c in selection.candidates if c.selected]) == 1
