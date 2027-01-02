"""What a turn asks of recall, through the real function: a call recall refuses reads as "nothing known"."""

from types import SimpleNamespace

from core.agent.turn.memory import retrieval
from core.memory.recall import retrieve
from core.memory.recall.types import MemoryRetrievalResult


async def test_a_turn_gets_what_recall_found(monkeypatch):
    found = MemoryRetrievalResult(items=(), recalled_count=3, filtered_count=0)

    async def search(question):
        assert (question.user_id, question.text, question.workspace_id) == ("u1", "雨量统计", "w1")
        return found

    on = SimpleNamespace(memory=SimpleNamespace(enabled=True, graph_enabled=False))
    monkeypatch.setattr(retrieve.backend, "settings", on)
    monkeypatch.setattr(retrieve, "_search_facts", search)
    monkeypatch.setattr(retrieve, "record_retrieved_refs", lambda *_args, **_kwargs: None)
    result = await retrieval.launch_memory_retrieval("u1", "雨量统计", workspace_id="w1")
    assert result == found and not result.degraded
