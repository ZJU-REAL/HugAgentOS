"""The card settles once, on the memories the write pipeline actually persisted."""

import time

import pytest

from core.evolution.settlement import settlement_runner as R


@pytest.fixture(autouse=True)
def persisted(monkeypatch):
    """Summaries settlement persists, captured instead of written to the database."""
    summaries = []
    monkeypatch.setattr(
        "core.evolution.settlement.settlement_runner.persist_summary",
        lambda message_id, summary: summaries.append(summary) or True,
    )
    R.reset_for_tests()
    yield summaries
    R.reset_for_tests()


def _item(handle="m-1"):
    return {"layer": "L2", "handle": handle, "text": "先核验主体再取数", "kind": "procedure"}


def _register(expects_memory=True):
    R.register_turn(message_id="m1", episode_id="ep1", expects_memory=expects_memory)


def test_a_turn_settles_exactly_once_after_the_pipeline_reports(persisted):
    _register()
    assert persisted == []
    R.report_memory_writes("m1", items=[_item()])
    R.report_memory_writes("m1", items=[_item(handle="m-2")])
    _register()
    (summary,) = persisted
    assert (summary.state, summary.entries[0].handle) == ("settled", "m-1")


def test_a_report_arriving_before_registration_is_not_lost(persisted):
    R.report_memory_writes("m1", items=[_item(handle="m-9")])
    assert persisted == []
    _register()
    assert persisted[0].entries[0].handle == "m-9"


def test_a_turn_with_memory_disabled_settles_immediately(persisted):
    _register(expects_memory=False)
    assert [s.state for s in persisted] == ["empty"]


@pytest.mark.parametrize(
    ("report", "state", "status"),
    [
        # Most turns; must reach a terminal state or the client polls until it gives up.
        ({"items": []}, "empty", None),
        ({"failed": True}, "settled", "failed"),
    ],
)
def test_a_pipeline_without_writes_still_settles(persisted, report, state, status):
    _register()
    R.report_memory_writes("m1", **report)
    assert persisted[0].state == state
    assert status is None or persisted[0].status == status


def test_the_watchdog_settles_a_turn_whose_pipeline_never_reports(persisted, monkeypatch):
    monkeypatch.setattr(R, "MEMORY_WAIT_SECONDS", 0.05)
    _register()
    deadline = time.monotonic() + 2.0
    while not persisted and time.monotonic() < deadline:
        time.sleep(0.02)
    assert [s.state for s in persisted] == ["empty"]
