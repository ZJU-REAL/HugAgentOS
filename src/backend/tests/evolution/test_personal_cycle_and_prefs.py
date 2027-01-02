"""Personal evolution scope, edition gating, and fine-grained preferences."""

from types import SimpleNamespace

import pytest
from core.evolution import edition
from core.evolution import prefs as PF
from core.evolution.constants import ONTOLOGY_NONE, ONTOLOGY_SPECIFIC
from core.evolution.cycle import loop as loop_module
from core.evolution.cycle import personal as PE
from core.evolution.cycle.candidates import records as candidate_records
from core.evolution.ir import EvolutionIR
from core.foundation.db.models.evolution import (
    EvolutionCandidate,
    EvolutionEpisode,
    EvolutionTraceEvent,
)


def _episodes(db, user, count, tools):
    for n in range(count):
        episode_id = f"{user}{n}"
        db.add(
            EvolutionEpisode(
                episode_id=episode_id,
                message_id=f"m-{episode_id}",
                user_id=user,
                privacy_class="tenant",
                quality_score=0.9,
                outcome={"verdict": "success"},
            )
        )
        for i, tool in enumerate(tools, start=1):
            db.add(
                EvolutionTraceEvent(
                    event_id=f"{episode_id}-{i}",
                    episode_id=episode_id,
                    message_id=f"m-{episode_id}",
                    seq=i,
                    event_type="tool.called",
                    payload={"tool_name": tool},
                )
            )
    db.commit()


def test_domain_packs_are_offered_by_name(memory_sessions):
    from core.foundation.db.models import OntologyPack

    with memory_sessions() as db:
        db.add(OntologyPack(pack_id="fin-risk", name="财务风控", domain="finance"))
        db.commit()
    assert edition.available_ontology_packs() == [
        {"pack_id": "fin-risk", "name": "财务风控", "active": False}
    ]


def test_a_personal_cycle_cannot_see_another_users_episodes(db):
    _episodes(db, "alice", 4, ["a", "b"])
    _episodes(db, "bob", 9, ["x", "y"])
    assert [v["tool_sequence"] for v in PE.load_personal_episodes("alice")] == [["a", "b"]] * 4
    assert PE.load_personal_episodes("nobody") == []
    assert PE.load_personal_episodes("") == []


def test_a_disabled_user_produces_no_candidates(db, monkeypatch):
    _episodes(db, "alice", 5, ["a", "b"])
    monkeypatch.setattr(PE, "resolve_prefs", lambda uid: {"enabled": False})
    assert PE.run_personal_cycle("alice")["skipped"] == "evolution_disabled_for_user"


def _skill_ir(support):
    rule = {
        "before": "a",
        "after": "b",
        "support": support,
        "contexts": 1,
        "validated_in": ["report"],
        "contradicted_in": [],
    }
    return EvolutionIR(
        target_kind="skill",
        target_asset_id="u1",
        base_version="v0",
        operation="new",
        changes=[{"tool_sequence": ["a", "b"], "ordering_constraints": [rule]}],
    )


def _file(ir):
    return candidate_records.persist_candidate(
        ir, credit={}, proposer="personal:alice", evidence_refs=[]
    )


def test_a_pattern_seen_again_does_not_queue_the_same_suggestion_twice(db):
    first = _file(_skill_ir(3))
    assert first and _file(_skill_ir(4)) == first
    assert db.query(EvolutionCandidate).count() == 1


def test_a_suggestion_filed_under_the_old_checksum_is_still_recognised(db):
    first = _file(_skill_ir(3))
    db.query(EvolutionCandidate).update({"change_checksum": "covered-the-counts"})
    db.commit()
    assert _file(_skill_ir(4)) == first


def test_cross_user_mining_is_skipped_without_the_entitlement(monkeypatch):
    monkeypatch.setattr(loop_module, "cross_user_mining_available", lambda: False)
    report = loop_module.run_evolution_cycle(limit=10)
    assert report["skipped"] == "cross_user_mining_requires_enterprise"
    assert report["candidates"] == []


def test_an_unreadable_license_reads_as_personal_mining_only(monkeypatch):
    def broken(_self, _feature):
        raise RuntimeError("license file unreadable")

    monkeypatch.setattr("edition_ee.licensing.manager.license_manager", SimpleNamespace(has=broken))
    assert edition.cross_user_mining_available() is False


@pytest.mark.parametrize(
    ("raw", "mode", "pack_id"),
    [
        (None, ONTOLOGY_NONE, ""),
        ({"ontology_mode": "whatever"}, ONTOLOGY_NONE, ""),
        # Otherwise every candidate would be rejected for an unresolvable reference.
        ({"ontology_mode": "specific", "ontology_pack_id": ""}, ONTOLOGY_NONE, ""),
        (
            {"ontology_mode": "specific", "ontology_pack_id": "enterprise"},
            ONTOLOGY_SPECIFIC,
            "enterprise",
        ),
        ({"ontology_mode": "any", "ontology_pack_id": "gone"}, "any", ""),
    ],
)
def test_ontology_preferences_always_resolve(raw, mode, pack_id):
    prefs = PF.normalise(raw)
    assert (prefs["ontology_mode"], prefs["ontology_pack_id"]) == (mode, pack_id)


def test_mechanisms_are_filtered_and_never_empty():
    assert PF.normalise({"mechanisms": ["skill", "bogus"]})["mechanisms"] == ["skill"]
    # An empty selection would silently disable evolution without saying so.
    assert PF.normalise({"mechanisms": []})["mechanisms"] == list(PF.ALL_MECHANISMS)


@pytest.mark.parametrize(("raw", "clamped"), [(0, 2), (999, 20), ("x", 3)])
def test_min_support_is_clamped_to_a_sane_range(raw, clamped):
    assert PF.normalise({"min_support": raw})["min_support"] == clamped


@pytest.mark.parametrize("mode", [ONTOLOGY_NONE, ONTOLOGY_SPECIFIC])
def test_no_ontology_configured_skips_the_concept_check(mode):
    assert PE._known_concepts({"ontology_mode": mode}) is None
