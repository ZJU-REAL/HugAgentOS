"""Trace events and Episode assembly: idempotent, never fatal, honest about replay."""

import asyncio
from types import SimpleNamespace

import core.agent.turn.wrap_up.evolution as evolution
import pytest
from core.agent.turn.memory import retrieval as memory_module
from core.evolution import prefs as user_settings
from core.evolution.constants import ASSET_SKILL, EV_TOOL_CALLED
from core.evolution.contract import AssetRef, build_bundle
from core.evolution.cycle import trigger
from core.evolution.evidence import events as EV
from core.evolution.evidence import trace_assembler as TA
from core.evolution.release.console_view import episode_to_dict
from core.evolution.settlement import settlement_runner
from core.foundation.db.models.evolution import EvolutionEpisode, EvolutionTraceEvent
from core.foundation.harness.execution_manifest import PromptManifestBuilder


def _boom(*_args, **_kwargs):
    raise RuntimeError("db down")


def _bundle(**kwargs):
    return build_bundle([AssetRef(kind=ASSET_SKILL, asset_id="s1", version="v1")], **kwargs)


def _sink(*payloads):
    sink = EV.TraceSink(run_id="r1", message_id="m1")
    for payload in payloads:
        sink.append(EV_TOOL_CALLED, payload)
    return sink


@pytest.fixture
def events(db_factory, monkeypatch):
    """Reads back the stored events; the pre-existing log tables are absent here."""
    monkeypatch.setattr(TA, "_count_existing_logs", lambda db, mid: {})

    def stored():
        with db_factory() as db:
            return db.query(EvolutionTraceEvent).order_by(EvolutionTraceEvent.seq).all()

    return stored


# TraceSink


def test_unserializable_payload_does_not_break_the_response_path():
    class Unserializable:
        def __repr__(self):
            raise RuntimeError("nope")

    assert EV.TraceSink(message_id="m1").append(EV_TOOL_CALLED, {"bad": Unserializable()})


def test_oversized_payload_is_replaced_by_a_reference():
    (event,) = _sink({"body": "x" * 20000}).events
    assert event.payload.get("_truncated") is True
    assert event.payload_ref.startswith("oversized:")
    assert "x" * 100 not in str(event.payload)


def test_flush_stores_events_in_order_and_ignores_retries(events):
    sink = _sink({"i": 0}, {"i": 1})
    assert sink.flush() == 2
    assert sink.flush() == 0
    # Another sink replaying the same (message_id, seq) is a duplicate as well.
    assert EV.persist_events(_sink({"i": 9}).events) == 0
    assert [(e.seq, e.payload["i"]) for e in events()] == [(1, 0), (2, 1)]


def test_database_failures_never_reach_the_user(monkeypatch):
    monkeypatch.setattr(EV, "SessionLocal", _boom)
    assert _sink({}).flush() == 0
    monkeypatch.setattr(TA, "SessionLocal", _boom)
    assert TA.assemble_episode(EV.TraceSink(message_id="m1", run_id="r1")) is None


# Episode assembly


def test_assembly_is_idempotent_and_claims_earlier_events(db, events):
    _sink({}).flush()
    first = TA.assemble_episode(EV.TraceSink(message_id="m1", run_id="r1"), bundle=_bundle())
    second = TA.assemble_episode(EV.TraceSink(message_id="m1", run_id="r1"), bundle=_bundle())
    assert first and first == second
    assert db.query(EvolutionEpisode).count() == 1
    assert {e.episode_id for e in events()} == {first}
    assert TA.assemble_episode(EV.TraceSink()) is None


def test_events_are_stored_with_their_episode(db, events):
    episode_id = TA.assemble_episode(_sink({"i": 0}, {"i": 1}))
    assert [(e.seq, e.episode_id) for e in events()] == [(1, episode_id), (2, episode_id)]
    assert db.query(EvolutionEpisode.event_count).scalar() == 2


def test_events_that_cannot_be_stored_do_not_cost_the_episode(db, events, monkeypatch):
    monkeypatch.setattr(TA, "event_rows", _boom)
    assert TA.assemble_episode(_sink({}))
    assert db.query(EvolutionEpisode.event_count).scalar() == 0
    assert events() == []


def test_objective_is_bounded_and_hashed_regardless_of_formatting(db, events):
    TA.assemble_episode(EV.TraceSink(message_id="m0"), objective="x" * 5000, bundle=_bundle())
    assert len(db.query(EvolutionEpisode).one().objective_preview) <= 400
    TA.assemble_episode(
        EV.TraceSink(message_id="m1"), objective="分析  产业链\n风险", bundle=_bundle()
    )
    TA.assemble_episode(
        EV.TraceSink(message_id="m2"), objective="分析 产业链 风险", bundle=_bundle()
    )
    assert len({e.objective_hash for e in db.query(EvolutionEpisode)}) == 2


def test_streaming_wrapper_persists_sanitized_execution_manifest(db, events, monkeypatch):
    builder = PromptManifestBuilder(
        context={
            "workspace_id": "workspace-70",
            "project_instructions": "private instruction must not be persisted",
        }
    )
    builder.add_prompt_section(
        "system/base",
        "private system prompt",
        origin="prompt-version:system-v7",
        trust="admin",
        priority=10,
        cache_class="stable_prefix",
        version="system-v7",
        sensitive=True,
    )
    manifest = builder.build(final_prompt="private system prompt")
    bundle = _bundle(execution_manifest=manifest.to_dict())

    monkeypatch.setattr(TA, "emit_tool_events", lambda *_a, **_kw: None)
    monkeypatch.setattr(memory_module, "get_last_retrieval", lambda _task: None)
    monkeypatch.setattr(user_settings, "resolve_for_user", lambda _u: {"privacy_class": "private"})
    monkeypatch.setattr(settlement_runner, "register_turn", lambda **_kw: None)
    monkeypatch.setattr(trigger, "schedule_personal", lambda _u: None)
    monkeypatch.setattr(trigger, "schedule_if_due", lambda: None)
    asyncio.run(
        evolution.assemble_episode_after_turn(
            message_id="manifest-message-70",
            run_id="manifest-run-70",
            chat_id="manifest-chat-70",
            user_id="manifest-user-70",
            objective="verify persistence",
            agent=SimpleNamespace(agent=SimpleNamespace(_jx_asset_bundle=bundle)),
        )
    )

    episode = db.query(EvolutionEpisode).filter_by(message_id="manifest-message-70").one()
    assert episode.bundle_partial is False
    assert episode.asset_bundle_id == bundle.bundle_id
    persisted = episode.asset_bundle["execution_manifest"]
    assert persisted["aggregate_hash"] == manifest.aggregate_hash
    assert "private system prompt" not in str(persisted)
    assert "private instruction must not be persisted" not in str(persisted)


@pytest.mark.parametrize(
    ("assembly", "eligible"),
    [
        pytest.param({"bundle": _bundle()}, True, id="fully_bound"),
        # Replay freezes everything else, which is unknown for the runs below.
        pytest.param({"bundle": _bundle(), "backfilled": True}, False, id="backfilled"),
        pytest.param({"bundle": _bundle(partial=True)}, False, id="partial"),
        pytest.param({"bundle": None}, False, id="no_bundle"),
    ],
)
def test_replay_eligibility(db, events, assembly, eligible):
    TA.assemble_episode(EV.TraceSink(message_id="m1"), **assembly)
    assert episode_to_dict(db.query(EvolutionEpisode).one())["replay_eligible"] is eligible
