from __future__ import annotations
from core.models import embedding_facts
from features.knowledge import kb_vector
from features.knowledge import vector_client
from core.models import embedding as vector_embedding

import sys
from types import ModuleType


def _capture_embedding_post(monkeypatch, spec):
    captured: dict = {}

    class _Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]}

    def _post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return _Response()

    monkeypatch.setattr(
        embedding_facts,
        "active_embedding",
        lambda: embedding_facts.ActiveEmbedding("http://embedding.test/v1", "embed-model", "secret", spec),
    )
    monkeypatch.setattr(vector_embedding.http_session(), "post", _post)
    return captured


def test_embed_text_uses_retrieval_timeout_and_omits_unsupported_dimensions(monkeypatch):
    captured = _capture_embedding_post(monkeypatch, embedding_facts.EmbeddingSpec(dim=3))

    vector = vector_embedding.embed_text("query", timeout=4.5)

    assert vector == [0.1, 0.2, 0.3]
    assert captured["timeout"] == 4.5
    assert captured["url"] == "http://embedding.test/v1/embeddings"
    assert "dimensions" not in captured["json"]


def test_embed_text_sends_dimensions_only_when_settled_as_supported(monkeypatch):
    spec = embedding_facts.EmbeddingSpec(dim=3, request_dimensions=3)
    captured = _capture_embedding_post(monkeypatch, spec)

    vector_embedding.embed_text("query")

    assert captured["json"]["dimensions"] == 3


def test_hybrid_search_forwards_timeout_to_milvus(monkeypatch):
    from features.knowledge import kb_vector

    captured: dict = {}

    fake_pymilvus = ModuleType("pymilvus")
    fake_pymilvus.AnnSearchRequest = object
    fake_pymilvus.RRFRanker = object
    fake_pymilvus.MilvusClient = object
    monkeypatch.setitem(sys.modules, "pymilvus", fake_pymilvus)

    class _Client:
        def search(self, **kwargs):
            captured.update(kwargs)
            return [
                [
                    {
                        "distance": 0.9,
                        "entity": {
                            "chunk_id": "chunk-1",
                            "parent_chunk_id": "chunk-1",
                            "row_type": "chunk",
                            "kb_id": "kb-1",
                            "document_id": "doc-1",
                            "title": "title",
                            "content": "content",
                            "chunk_index": 0,
                        },
                    }
                ]
            ]

    monkeypatch.setattr(
        vector_client, 'get_or_create_collection', lambda **kwargs: captured.update(kwargs)
    )
    monkeypatch.setattr(vector_client, 'get_client', lambda: _Client())
    monkeypatch.setattr(vector_client, 'is_lite', lambda: True)

    hits = kb_vector.hybrid_search(
        "user-1",
        ["kb-1"],
        "query",
        [0.1, 0.2],
        timeout=6.0,
    )

    assert hits[0]["chunk_id"] == "chunk-1"
    assert captured["timeout"] == 6.0
