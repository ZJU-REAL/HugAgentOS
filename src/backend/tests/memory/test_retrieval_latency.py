"""One retrieval waits for the slower layer, not for both, and keeps its database work off the loop."""

import asyncio
import threading

import core.memory.graph as graph
import core.memory.queries as queries
import core.memory.ref_shadow as ref_shadow
import pytest
from core.db.models import MemoryRefShadow
from core.memory import pipeline, weights
from sqlalchemy.orm import sessionmaker


class _Store:
    def __init__(self, items, on_search=lambda: None):
        self.items, self.on_search = items, on_search

    def search(self, _query, *, filters, top_k):
        self.on_search()
        return {"results": [dict(item) for item in self.items]}


def _fact(index, text="事实", score=0.9):
    return {"id": f"m{index}", "memory": f"{text}{index}", "score": score, "metadata": {}}


@pytest.fixture
def memory(monkeypatch, memory_sessions):
    # The application's sessions do not flush before a query.
    unflushed = sessionmaker(bind=memory_sessions.kw["bind"], autoflush=False)
    monkeypatch.setattr(ref_shadow, "SessionLocal", unflushed)
    monkeypatch.setattr(pipeline, "milvus_breaker", pipeline.CircuitBreaker(name="t"))
    for name in ("enabled", "graph_enabled"):
        monkeypatch.setitem(queries.backend.settings.memory.__dict__, name, True)
    weights.invalidate()

    def install(store, relations=(), before_relations=None):
        async def search(_user, _query, *, workspace_id, limit):
            if before_relations is not None:
                await before_relations()
            return list(relations)

        monkeypatch.setattr(queries.backend, "_get_memory", lambda: store)
        monkeypatch.setattr(graph, "search_graph_relations", search)

    yield install
    weights.invalidate()


_RELATION = {"source": "a", "relationship": "依赖", "target": "b", "relation_id": "grel_1"}


@pytest.mark.asyncio
async def test_both_layers_are_searched_at_the_same_time(memory):
    vector_started, graph_started = threading.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()

    def vector():
        vector_started.set()
        # Each side waits for the other to start: a sequential search in either order fails.
        asyncio.run_coroutine_threadsafe(asyncio.wait_for(graph_started.wait(), 5), loop).result(6)

    async def relations():
        graph_started.set()
        assert await asyncio.to_thread(vector_started.wait, 5)

    memory(_Store([_fact(1)], vector), [_RELATION], relations)
    result = await asyncio.wait_for(queries.retrieve_memories_structured("u", "q"), 10)
    assert [item.memory_id for item in result.items] == ["m1"]
    assert [relation.relation_id for relation in result.relations] == ["grel_1"]
    assert not result.degraded


@pytest.mark.asyncio
async def test_a_failed_vector_search_still_serves_the_graph(memory):
    def fail():
        raise ValueError("bad vector")

    memory(_Store([], fail), [_RELATION])
    result = await queries.retrieve_memories_structured("u", "q")
    assert (result.degraded, result.degrade_reason) == (True, "search_failed")
    assert [relation.source for relation in result.relations] == ["a"]


@pytest.mark.asyncio
async def test_a_timeout_stops_the_graph_search_too(memory):
    stopped = asyncio.Event()

    async def hang():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    memory(_Store([_fact(1)]), [], hang)
    result = await queries.retrieve_memories_structured("u", "q", timeout_s=0.2)
    assert result.degrade_reason == "timeout"
    await asyncio.wait_for(stopped.wait(), 2)


@pytest.mark.asyncio
async def test_sightings_are_counted_once_per_retrieved_entry(memory, memory_sessions):
    # Two stored rows with the same text are one memory: one ref, seen twice.
    memory(_Store([_fact(1), _fact(2), {**_fact(1), "id": "m9"}]), [_RELATION])
    for _ in range(2):
        await queries.retrieve_memories_structured("u", "q")
    with memory_sessions() as db:
        rows = db.query(MemoryRefShadow).all()
        seen = {row.content_preview: (row.seen_count, row.external_id) for row in rows}
    assert seen == {"事实1": (4, "m9"), "事实2": (2, "m2"), "a → 依赖 → b": (2, "grel_1")}
