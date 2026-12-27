"""Observation payloads shrink to the event limit and always terminate."""
from __future__ import annotations

import threading

from features.desktop.observability import projection
from features.desktop.constants import FIELDS


def _call_with_deadline(fn, seconds: float = 10.0):
    box = {}
    worker = threading.Thread(target=lambda: box.setdefault("value", fn()), daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), "public_payload did not finish"
    return box["value"]


def test_payload_that_cannot_reach_the_limit_still_returns():
    # Every field already at the 8192-character cut size in 4-byte characters:
    # cutting the largest one again changes nothing, which used to spin forever.
    fields = FIELDS["tool"].split()
    payload = {k: "😀" * 9000 for k in fields}
    result = _call_with_deadline(lambda: projection.public_payload("tool", payload))
    assert result["truncated"] is True
    assert result.pop("duration_ms") is None  # not a number
    assert all(v.endswith("\n[truncated]") for k, v in result.items() if k not in {"chat_id", "message_id", "truncated"})
