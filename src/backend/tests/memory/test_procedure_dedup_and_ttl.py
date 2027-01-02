"""Pre-write dedup, strength-tiered TTL, and TTL expiry computation."""
from datetime import date
from types import SimpleNamespace

import pytest

from core.memory.vector import client as memory_backend
from core.memory.vector import procedures as S
from core.memory.context import MemoryContext
from core.memory.writing import writers as W
from core.memory.writing.router import ExtractorType
from core.memory.vector.expiry import entry_expiry_date
from core.memory.vector.health import CircuitBreaker
from tests.memory.memory_writer_support import _breaker_closed  # noqa: F401 (autouse fixture)


@pytest.fixture
def ctx():
    return MemoryContext(user_id="u1", workspace_id="default", write_enabled=True, message_id="m1")


def _procedural(rule="做财务分析前先核验公司主体", strength="strong"):
    return {ExtractorType.PROCEDURAL: {"procedures": [{"rule": rule, "why": "", "applies_to": "", "strength": strength}]}}


def _patch_procedure_writer(monkeypatch, *, similar=None):
    saves, reinforced = [], []

    async def fake_similar(_ctx, _content, **_):
        return similar

    async def fake_reinforce(sim, **_receipts):
        reinforced.append(sim["id"])

    async def fake_save(**kwargs):
        saves.append(kwargs)
        return f"mem-{len(saves)}"

    monkeypatch.setattr(W, "find_similar_procedure", fake_similar)
    monkeypatch.setattr(W, "reinforce_procedure_entry", fake_reinforce)
    monkeypatch.setattr(W, "save_procedure_entry", fake_save)
    return saves, reinforced


@pytest.mark.asyncio
async def test_a_near_duplicate_reinforces_instead_of_appending(ctx, monkeypatch):
    saves, reinforced = _patch_procedure_writer(
        monkeypatch,
        similar={"id": "mem-old", "memory": "财务分析前先核验主体", "score": 0.95, "metadata": {}},
    )
    written = await W.write_layered(_procedural(), ctx)
    assert saves == [] and reinforced == ["mem-old"]
    assert [(item["handle"], item["action"]) for item in written] == [("mem-old", "reinforce")]


@pytest.mark.asyncio
async def test_writes_that_keep_failing_open_the_breaker(ctx, monkeypatch):
    """Recall shares the breaker: with the store down it must stop asking, not wait every time."""
    breaker = CircuitBreaker(name="t", failure_threshold=2, success_threshold=1, timeout=60)
    monkeypatch.setattr(S, "milvus_breaker", breaker)
    monkeypatch.setattr(W, "milvus_breaker", breaker)

    async def nothing_similar(_ctx, _content):
        return None

    async def down(_op, *, run):
        raise ConnectionError("connection refused")

    monkeypatch.setattr(W, "find_similar_procedure", nothing_similar)
    monkeypatch.setattr(S.backend, "call_store", down)
    for _ in range(2):
        assert not breaker.is_open()
        with pytest.raises(ConnectionError):
            await W.write_layered(_procedural(), ctx)
    assert breaker.is_open()


@pytest.mark.asyncio
async def test_strength_decides_the_ttl_of_a_new_entry(ctx, monkeypatch):
    saves, _ = _patch_procedure_writer(monkeypatch)
    await W.write_layered(_procedural(strength="strong"), ctx)
    await W.write_layered(_procedural(rule="周报口径按自然周", strength="weak"), ctx)
    await W.write_layered({ExtractorType.PROCEDURAL: {"procedures": [{"rule": "结论放最前面"}]}}, ctx)

    assert saves[0]["ttl_days"] == W.settings.memory.procedure_ttl_days
    assert saves[0]["memory_meta"]["strength"] == "strong"
    assert saves[1]["ttl_days"] == W.settings.memory.procedure_weak_ttl_days
    assert saves[1]["memory_meta"]["strength"] == "weak"
    assert saves[2]["ttl_days"] == W.settings.memory.procedure_weak_ttl_days  # unmarked counts as weak
    assert saves[1]["memory_meta"]["seen_count"] == 1


@pytest.mark.asyncio
async def test_effect_receipt_uses_exact_strong_milvus_query_beyond_list_cap(ctx, monkeypatch, patch_memory_settings):
    calls = []

    class Client:
        def query(self, **kwargs):
            calls.append(kwargs)
            return [{"id": "mem-250", "metadata": {"data": "先核验主体", "outbox_effect_ids": ["job-1:hash-a"]}}]

    class Memory:
        vector_store = SimpleNamespace(client=Client(), collection_name="memories")

        def get_all(self, **_kwargs):
            raise AssertionError("bounded top_k scan must not be used for a real Milvus store")

    patch_memory_settings(memory_backend)
    monkeypatch.setattr(memory_backend, "get_memory", lambda: Memory())

    found = await S.find_procedure_by_effect_id(ctx, "job-1:hash-a")
    assert found["id"] == "mem-250"
    assert found["memory"] == "先核验主体"
    assert calls[0]["consistency_level"] == "Strong"
    assert "json_contains" in calls[0]["filter"]
    assert "job-1:hash-a" in calls[0]["filter"]


@pytest.mark.asyncio
async def test_reinforcement_retains_every_receipt_from_current_candidate(ctx, monkeypatch, patch_memory_settings):
    updates = []

    class Memory:
        def update(self, memory_id, data, *, metadata):
            updates.append((memory_id, metadata, data))

    patch_memory_settings(memory_backend, procedure_ttl_days=365)
    monkeypatch.setattr(memory_backend, "get_memory", lambda: Memory())
    similar = {
        "id": "mem-1",
        "memory": "先核验主体",
        "metadata": {
            "seen_count": 2,
            "outbox_effect_id": "job-1:hash-a",
            "outbox_effect_ids": ["job-1:hash-a", "older-job:old-hash"],
        },
    }

    await S.reinforce_procedure_entry(
        similar, effect_id="job-1:hash-b", candidate_receipts=["job-1:hash-a"]
    )
    patch = updates[0][1]
    assert patch["seen_count"] == 3
    assert patch["outbox_effect_id"] == "job-1:hash-b"
    assert patch["outbox_effect_ids"] == ["job-1:hash-a", "job-1:hash-b"]


@pytest.mark.parametrize(
    "meta, expected",
    [
        ({"expiration_date": "2026-01-31", "ttl_days": 1, "created_at": "2020-01-01T00:00:00"}, date(2026, 1, 31)),
        ({"ttl_days": 10, "created_at": "2026-01-01T12:00:00+00:00"}, date(2026, 1, 11)),
        ({"ttl_days": 10, "created_at": "2026-01-01T12:00:00", "updated_at": "2026-03-01T00:00:00Z"}, date(2026, 3, 11)),
        # Unparseable or missing data never expires.
        ({}, None),
        (None, None),
        ({"ttl_days": "not-a-number", "created_at": "2026-01-01T00:00:00"}, None),
        ({"ttl_days": 10}, None),
        ({"ttl_days": 0, "created_at": "2026-01-01T00:00:00"}, None),
        ({"expiration_date": "soonish"}, None),
    ],
)
def test_entry_expiry_date(meta, expected):
    assert entry_expiry_date(meta) == expected
