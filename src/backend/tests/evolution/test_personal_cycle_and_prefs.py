"""Personal evolution scope, edition gating, and fine-grained preferences."""

import builtins
import sys

import pytest

from core.db.models.evolution import EvolutionEpisode, EvolutionTraceEvent
from core.evolution.constants import ONTOLOGY_NONE, ONTOLOGY_SPECIFIC
from core.evolution.cycle import candidate_records
from core.evolution.cycle import loop as loop_module
from core.evolution.profiles import personal as PE
from core.evolution.profiles import prefs as PF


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


def test_a_personal_cycle_cannot_see_another_users_episodes(db):
    _episodes(db, "alice", 4, ["a", "b"])
    _episodes(db, "bob", 9, ["x", "y"])
    assert [v["tool_sequence"] for v in PE.load_personal_episodes("alice")] == [["a", "b"]] * 4
    assert PE.load_personal_episodes("nobody") == []
    assert PE.load_personal_episodes("") == []


def test_a_disabled_user_produces_no_candidates(db, monkeypatch):
    _episodes(db, "alice", 5, ["a", "b"])
    monkeypatch.setattr(PF, "resolve_prefs", lambda uid: {"enabled": False})
    assert PE.run_personal_cycle("alice")["skipped"] == "evolution_disabled_for_user"


def test_cross_user_mining_is_skipped_without_the_entitlement(monkeypatch):
    monkeypatch.setattr(candidate_records, "cross_user_mining_available", lambda: False)
    report = loop_module.run_evolution_cycle(limit=10)
    assert report["skipped"] == "cross_user_mining_requires_enterprise"
    assert report["candidates"] == []


def test_a_missing_licensing_module_reads_as_community(monkeypatch):
    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name.startswith("edition_ee"):
            raise ImportError("no edition_ee in community tree")
        return real_import(name, *args, **kwargs)

    # Evict just the modules the check imports: a cached one would never reach
    # ``__import__``, and evicting all of edition_ee would re-register its tables.
    for name in ("edition_ee.licensing.features", "edition_ee.licensing.manager"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(builtins, "__import__", blocked)
    assert candidate_records.cross_user_mining_available() is False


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
