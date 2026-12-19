from __future__ import annotations

import sys
from types import ModuleType

import pytest

from core.models import embedding as vector_embedding
from features.knowledge import kb_vector_state, vector_client


class _ExistingCollectionClient:
    def __init__(self, existing_dim: int | None = None, describe_error: Exception | None = None):
        self.existing_dim = existing_dim
        self.describe_error = describe_error
        self.drop_called = False

    def has_collection(self, *_args, **_kwargs) -> bool:
        return True

    def describe_collection(self, *_args, **_kwargs) -> dict:
        if self.describe_error is not None:
            raise self.describe_error
        params = {} if self.existing_dim is None else {"dim": self.existing_dim}
        return {"fields": [{"name": "dense_embedding", "params": params}]}

    def drop_collection(self, *_args, **_kwargs) -> None:
        self.drop_called = True

    def create_schema(self, *_args, **_kwargs):
        raise AssertionError("an existing collection must never be recreated implicitly")


def _wire_client(monkeypatch, *, existing_dim=None, describe_error=None, detected_dim=2048):
    fake_pymilvus = ModuleType("pymilvus")
    fake_pymilvus.DataType = object
    monkeypatch.setitem(sys.modules, "pymilvus", fake_pymilvus)
    client = _ExistingCollectionClient(existing_dim=existing_dim, describe_error=describe_error)
    monkeypatch.setattr(vector_client, "get_client", lambda: client)
    monkeypatch.setattr(vector_embedding, "embedding_dim", lambda: detected_dim)
    monkeypatch.setattr(kb_vector_state, "VERIFIED_COLLECTION_DIM", None)
    return client


@pytest.mark.parametrize(
    "existing_dim,describe_error,detected_dim,match",
    [
        (2048, None, 1024, "维度不匹配"),
        (None, ConnectionError("milvus unavailable"), 2048, "无法确认现有知识库集合的向量维度"),
        (None, None, 2048, "dim 参数缺失"),
    ],
    ids=["dimension_mismatch", "probe_failure", "missing_dim_metadata"],
)
def test_unsafe_dimension_check_preserves_existing_collection(
    monkeypatch, existing_dim, describe_error, detected_dim, match
):
    client = _wire_client(
        monkeypatch, existing_dim=existing_dim, describe_error=describe_error, detected_dim=detected_dim
    )
    with pytest.raises(RuntimeError, match=match):
        vector_client.get_or_create_collection(timeout=3.0)
    assert client.drop_called is False and kb_vector_state.VERIFIED_COLLECTION_DIM is None


def test_matching_dimension_marks_existing_collection_verified(monkeypatch):
    client = _wire_client(monkeypatch, existing_dim=2048, detected_dim=2048)
    vector_client.get_or_create_collection(timeout=3.0)
    assert client.drop_called is False and kb_vector_state.VERIFIED_COLLECTION_DIM == 2048
