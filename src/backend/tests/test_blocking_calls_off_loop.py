"""Slow synchronous work reached from async code runs in worker threads, never on the event loop."""

import threading

import pytest

from core.models.vision import attachments
from core.runs.tool_effects.journal import ToolEffectJournal
from core.runs.tool_effects.recovery import recover_incomplete_tool_effects


@pytest.fixture
def threads():
    """Wrap a function so that the threads it runs on are collected."""
    seen = {}

    def record(name, result=None, fn=None):
        def wrapper(*args, **kwargs):
            seen.setdefault(name, set()).add(threading.current_thread())
            return fn(*args, **kwargs) if fn else result

        return wrapper

    record.seen = seen
    return record


async def test_image_attachments_are_downloaded_in_order(monkeypatch, threads):
    import core.models.vision as vision
    from core.models.vision import service

    described = []

    class Bridge:
        async def describe_many(self, payloads):
            described.extend(payloads)
            return [None for _ in payloads]

    monkeypatch.setattr(service, "is_available", lambda: True)
    monkeypatch.setattr(vision, "get_vision_bridge", Bridge)
    download = threads("download", fn=lambda file_id, *_a, **_k: None if file_id == "gone" else file_id.encode())
    files = [{"file_id": i, "name": i, "mime_type": "image/PNG"} for i in ("a", "gone", "b")]
    result = await attachments.transcribe_attachments(files, user_id="u", download_bytes=download)
    assert described == [(b"a", "image/png"), (b"b", "image/png")] and result.names == ["a", "b"]
    assert threading.current_thread() not in threads.seen["download"]


async def test_tool_recovery_sweep(monkeypatch, threads):
    """Its row locks may wait for a running chat's commit."""
    journal = ToolEffectJournal(lambda: pytest.fail("no database in this test"))
    monkeypatch.setattr(journal, "pending_effect_ids", lambda: ["effect"])
    for name in ("settle_terminal_run_intent", "claim_recovery_intent"):
        monkeypatch.setattr(journal, name, threads(name))
    assert await recover_incomplete_tool_effects(journal=journal) == []
    assert len(threads.seen) == 2
    assert all(threading.current_thread() not in used for used in threads.seen.values())
