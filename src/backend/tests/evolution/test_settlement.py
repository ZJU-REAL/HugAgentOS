"""Per-turn settlement: the card reports memory, and nothing else."""

import pytest

from core.evolution.constants import SETTLE_EMPTY, SETTLE_PENDING, SETTLE_SETTLED
from core.evolution.settlement import settlement as S
from core.memory.writing.writers import _LAYER_PROCEDURE, _LAYER_PROFILE


def _entry(handle="m-1", text="做财务分析前先核验主体", layer=_LAYER_PROCEDURE, **kw):
    return {"layer": layer, "handle": handle, "text": text, **kw}


def test_written_memories_are_reported_with_their_handles():
    payload = S.settle_turn(
        message_id="m1",
        episode_id="ep1",
        memory_entries=[
            _entry(why="同名公司会串数据", applies_to="财务分析"),
            _entry(handle="identity.dept", text="研发中心", layer=_LAYER_PROFILE),
        ],
    ).to_dict()
    assert (payload["state"], payload["status"]) == (SETTLE_SETTLED, S.ST_WRITTEN)
    assert payload["gain"] == 2
    procedure, profile = payload["entries"]
    assert (procedure["handle"], procedure["layer"]) == ("m-1", _LAYER_PROCEDURE)
    assert (procedure["why"], procedure["applies_to"]) == ("同名公司会串数据", "财务分析")
    assert (profile["handle"], profile["layer"]) == ("identity.dept", _LAYER_PROFILE)


@pytest.mark.parametrize(
    "turn",
    [
        # The card offers edit and delete on every row, which need a handle.
        pytest.param({"memory_entries": [_entry(handle="")]}, id="no_handle"),
        pytest.param({"memory_enabled": False, "memory_entries": [_entry()]}, id="memory_disabled"),
    ],
)
def test_a_turn_with_nothing_to_show_settles_empty(turn):
    summary = S.settle_turn(message_id="m1", **turn)
    assert (summary.state, summary.gain, summary.entries) == (SETTLE_EMPTY, 0, [])


def test_pending_payload_tells_the_client_what_to_watch():
    payload = S.pending_payload(message_id="m1")
    assert (payload["message_id"], payload["state"]) == ("m1", SETTLE_PENDING)
