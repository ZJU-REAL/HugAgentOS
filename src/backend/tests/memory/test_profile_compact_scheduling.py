"""Profile compaction is scheduled as a durable outbox row, not an event-loop task."""
from __future__ import annotations

import pytest

from core.db.models import MemoryOutbox
from core.memory import profile as profile_mod
from core.memory.context import MemoryContext


@pytest.fixture
def factory(outbox_env, monkeypatch):
    factory = outbox_env(reset_semaphore=False)
    monkeypatch.setattr(profile_mod, "_audit_sync_safe", lambda *_args: None)
    return factory


def _compact_jobs(factory, user_id):
    with factory() as db:
        return [
            row
            for row in db.query(MemoryOutbox).filter(MemoryOutbox.job_kind == "profile_compact").all()
            if (row.payload_json or {}).get("ctx", {}).get("user_id") == user_id
        ]


def test_schedule_compact_swallows_enqueue_failure(factory, monkeypatch):
    def boom(_ctx):
        raise RuntimeError("db down")

    monkeypatch.setattr("core.memory.outbox.enqueue_profile_compaction", boom)
    profile_mod._schedule_compact(MemoryContext(user_id="u-fail", write_enabled=True), None)
    assert _compact_jobs(factory, "u-fail") == []


@pytest.mark.parametrize("max_chars, expected_jobs", [(5, 1), (10_000, 0)])
def test_patch_enqueues_compaction_only_when_over_limit(
    factory, patch_memory_settings, max_chars, expected_jobs
):
    patch_memory_settings(profile_mod, profile_max_chars=max_chars)
    user_id = f"u-patch-{max_chars}"
    ctx = MemoryContext(user_id=user_id, message_id=f"m-{max_chars}", write_enabled=True)
    assert profile_mod._patch_sync(ctx, "喜欢简洁的回答", None, []) is True
    assert len(_compact_jobs(factory, user_id)) == expected_jobs
