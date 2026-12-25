"""Automatic cycle triggering: enough new evidence, debounced, one at a time, never raising."""

from datetime import datetime, timedelta, timezone

import pytest
from core.evolution.cycle import loop as loop_module
from core.evolution.cycle import trigger as T

_NOW = datetime(2026, 7, 30, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def episode_count(monkeypatch):
    def set_count(total):
        monkeypatch.setattr(T, "_episode_count", lambda: total)

    T.reset_for_tests()
    yield set_count
    T.reset_for_tests()


@pytest.mark.parametrize(
    ("total", "last_cycle", "due", "reason"),
    [
        pytest.param(3, None, False, "insufficient_new_evidence", id="too_few_episodes"),
        pytest.param(12, None, True, "12_new_episodes", id="enough_episodes"),
        pytest.param(100, (50, 5), False, "debounce", id="burst"),
        pytest.param(100, (50, T.DEBOUNCE_SECONDS + 1), True, "50_new", id="debounce_expired"),
        # The same corpus must not re-trigger after a cycle.
        pytest.param(
            50,
            (50, T.DEBOUNCE_SECONDS + 1),
            False,
            "insufficient_new_evidence:0",
            id="only_new_episodes_count",
        ),
    ],
)
def test_when_a_cycle_is_due(episode_count, total, last_cycle, due, reason):
    episode_count(total)
    if last_cycle:
        seen, seconds_ago = last_cycle
        T._mark_started(seen, now=_NOW - timedelta(seconds=seconds_ago))
        T._mark_finished()
    got, why = T.should_trigger(now=_NOW)
    assert got is due and reason in why


def test_a_running_cycle_blocks_another(episode_count):
    episode_count(100)
    T._mark_started(0)
    assert T.should_trigger(now=_NOW) == (False, "cycle_already_running")


def test_disabled_or_unreadable_state_declines(episode_count, monkeypatch):
    def db_down():
        raise RuntimeError("db down")

    monkeypatch.setattr(T, "_episode_count", db_down)
    assert T.should_trigger(now=_NOW) == (False, "count_unavailable")
    episode_count(999)
    monkeypatch.setattr(T, "AUTO_TRIGGER_ENABLED", False)
    assert T.should_trigger(now=_NOW) == (False, "auto_trigger_disabled")


def test_cycle_failure_is_swallowed_and_releases_the_lock(episode_count, monkeypatch):
    started = []

    def fail(**_kwargs):
        started.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(loop_module, "run_evolution_cycle", fail)
    episode_count(1)
    assert T.run_cycle_if_due() is None and started == []
    episode_count(50)
    assert T.run_cycle_if_due() is None and started == [1]
    assert T.process_state().running is False


def test_status_explains_why_it_has_not_run(episode_count):
    episode_count(2)
    state = T.status()
    assert state["due"] is False
    assert "insufficient_new_evidence" in state["reason"]
    assert state["min_new_episodes"] == T.MIN_NEW_EPISODES


def test_one_worker_runs_a_cycle_per_window(episode_count, monkeypatch):
    """The debounce is per process; the shared store keeps several workers from repeating the cycle."""
    import fakeredis
    from core.infra import redis

    server, ran = fakeredis.FakeServer(), []
    monkeypatch.setattr(redis, "redis_configured", lambda: True)
    monkeypatch.setattr(
        redis,
        "create_sync_client",
        lambda: fakeredis.FakeRedis(server=server, decode_responses=True),
    )
    monkeypatch.setattr(loop_module, "run_evolution_cycle", lambda **_kw: ran.append(1) or {})
    episode_count(50)
    assert T.run_cycle_if_due() == {}
    T.reset_for_tests()  # another worker, with its own state
    assert T.run_cycle_if_due() is None and ran == [1]
    assert T.process_state().running is False
    assert T.should_trigger()[1].startswith("debounce")

    def down():
        raise ConnectionError("store down")

    monkeypatch.setattr(redis, "create_sync_client", down)
    T.reset_for_tests()
    assert T.run_cycle_if_due() == {} and ran == [1, 1]


def test_no_episodes_are_counted_where_the_cycle_may_not_run(monkeypatch):
    from core.evolution.cycle import candidate_records

    monkeypatch.setattr(candidate_records, "cross_user_mining_available", lambda: False)
    monkeypatch.setattr(T, "_episode_count", lambda: pytest.fail("counted"))
    assert T.schedule_if_due() is False
