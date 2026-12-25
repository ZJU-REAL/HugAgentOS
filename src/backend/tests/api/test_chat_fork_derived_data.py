"""Copied chat history never becomes fresh usage or evolution evidence."""

from uuid import uuid4

from tests.api.chat_fork_fixtures import fork_env  # noqa: F401


def test_scheduled_backfill_does_not_create_episodes_for_forked_history(fork_env, monkeypatch):
    from core.db.models import ToolCallLog
    from core.db.models.evolution import EvolutionEpisode, EvolutionTraceEvent
    from core.evolution import backfill
    from core.evolution.evidence import trace_assembler, trace_store

    client, sessions, _ = fork_env
    with sessions() as db:
        for model in (ToolCallLog, EvolutionEpisode, EvolutionTraceEvent):
            model.__table__.create(db.get_bind())
    for module in (backfill, trace_assembler, trace_store):
        monkeypatch.setattr(module, "SessionLocal", sessions)
    # Sanitization and unrelated execution log tables have their own tests.
    monkeypatch.setattr(trace_assembler, "sanitized_preview", lambda text, **kwargs: text)
    monkeypatch.setattr(trace_assembler, "_count_existing_logs", lambda db, mid: {})
    response = client.post("/v1/chats/source/fork", json={"request_id": str(uuid4())})
    assert response.status_code == 201
    first = backfill.backfill_episodes(max_batches=3)
    assert first["scanned"] == 2
    assert first["created"] == 2
    with sessions() as db:
        assert {row.message_id for row in db.query(EvolutionEpisode)} == {"a1", "a2"}
    second = backfill.backfill_episodes(max_batches=3)
    assert second["scanned"] == second["created"] == 0
