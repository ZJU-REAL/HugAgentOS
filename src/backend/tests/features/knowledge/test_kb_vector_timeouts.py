from __future__ import annotations

import pytest

from core.models.retrieval import embedding_facts
from core.models.retrieval import embedding as vector_embedding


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


@pytest.mark.parametrize("dimensions", [{}, {"dimensions": 3}])
def test_embed_text_uses_retrieval_timeout_and_sends_only_supported_dimensions(
    monkeypatch, dimensions
):
    spec = embedding_facts.EmbeddingSpec(dim=3, request_dimensions=dimensions.get("dimensions"))
    captured = _capture_embedding_post(monkeypatch, spec)

    vector = vector_embedding.embed_text("query", timeout=4.5)

    assert vector == [0.1, 0.2, 0.3]
    assert captured["timeout"] == 4.5
    assert captured["url"] == "http://embedding.test/v1/embeddings"
    assert {k: v for k, v in captured["json"].items() if k == "dimensions"} == dimensions




