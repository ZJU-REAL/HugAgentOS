"""Reconstructing Episodes for answers that have none."""

from contextlib import nullcontext
from types import SimpleNamespace

from core.evolution import backfill


def test_backfill_ends_when_the_rest_cannot_be_assembled(monkeypatch):
    """Messages that never become Episodes come back in every batch; they must not keep it running."""
    waiting = [
        SimpleNamespace(message_id=f"m{i}", chat_id="c1", created_at=None, chat_seq=i)
        for i in range(4)
    ]
    selections = []

    def candidates(_db, *, since, until, limit):
        selections.append(1)
        assert len(selections) < 10
        return waiting[:limit]

    def assemble(sink, **_kwargs):
        message_id = sink.message_id
        if message_id not in ("m0", "m1"):
            return None
        waiting[:] = [row for row in waiting if row.message_id != message_id]
        return "ep_" + message_id

    monkeypatch.setattr(backfill, "SessionLocal", lambda: nullcontext(None))
    monkeypatch.setattr(backfill, "_candidate_messages", candidates)
    monkeypatch.setattr(backfill, "_users_for", lambda _db, _chats: {})
    monkeypatch.setattr(backfill, "_objective_for", lambda *_a: "")
    monkeypatch.setattr(backfill, "tool_rows_for", lambda *_a: [])
    monkeypatch.setattr(backfill, "assemble_episode", assemble)
    stats = backfill.backfill_episodes(batch_size=2)
    assert (stats["created"], stats["skipped"], stats["batches"]) == (2, 2, 2)
