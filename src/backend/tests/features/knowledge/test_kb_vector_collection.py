"""Collection lifecycle: resolution, caching, schema, search params, row shaping, write ordering."""
from __future__ import annotations

import pytest

from core.models.retrieval import embedding as vector_embedding
from features.knowledge import kb_vector, kb_vector_state, vector_client, vector_indexing
from tests.features.knowledge.kb_vector_support import CURRENT, LEGACY, FakeClient, install_fake_pymilvus
from features.knowledge.vector_client import PARTITION_COUNT


@pytest.fixture(autouse=True)
def server(monkeypatch):
    monkeypatch.setattr(vector_client, "is_lite", lambda: False)


@pytest.fixture
def current_client(monkeypatch):
    """A resolved current collection; collection creation is out of the picture."""
    client = FakeClient({CURRENT})
    monkeypatch.setattr(vector_client, "get_client", lambda: client)
    monkeypatch.setattr(vector_client, "get_or_create_collection", lambda **_: None)
    return client


@pytest.mark.parametrize(
    "lite, existing, expected, index",
    [
        (False, {LEGACY}, LEGACY, "ivf"),
        (False, {LEGACY, CURRENT}, CURRENT, "hnsw"),
        (False, set(), CURRENT, "hnsw"),
        (True, {CURRENT}, LEGACY, "lite"),
    ],
)
def test_resolution_keeps_legacy_until_migrated(monkeypatch, lite, existing, expected, index):
    monkeypatch.setattr(vector_client, "is_lite", lambda: lite)
    assert vector_client.resolve_collection(FakeClient(existing)) == expected
    assert kb_vector_state.COLLECTION_NAME == expected
    assert kb_vector_state.ACTIVE_INDEX == index




def test_ready_collection_costs_no_round_trip(monkeypatch):
    client = FakeClient({CURRENT}, dim=8)
    monkeypatch.setattr(vector_client, "get_client", lambda: client)
    monkeypatch.setattr(vector_embedding, "embedding_dim", lambda: 8)

    vector_client.get_or_create_collection()
    first = len(client.calls)
    for _ in range(5):
        vector_client.get_or_create_collection()

    assert first > 0
    assert len(client.calls) == first




@pytest.mark.parametrize(
    "existing_dim, describe_error, match",
    [
        (2048, None, "维度不匹配"),
        (None, ConnectionError("milvus unavailable"), "无法确认现有知识库集合的向量维度"),
        (None, None, "dim 参数缺失"),
    ],
    ids=["dimension_mismatch", "probe_failure", "missing_dim_metadata"],
)
def test_unsafe_dimension_check_preserves_existing_collection(
    monkeypatch, existing_dim, describe_error, match
):
    class Existing(FakeClient):
        def describe_collection(self, name, **_):
            if describe_error is not None:
                raise describe_error
            params = {} if existing_dim is None else {"dim": existing_dim}
            return {"fields": [{"name": "dense_embedding", "params": params}]}

        def drop_collection(self, *_args, **_kwargs):
            pytest.fail("an existing collection must never be dropped implicitly")

    client = Existing({CURRENT})
    monkeypatch.setattr(vector_client, "get_client", lambda: client)
    monkeypatch.setattr(vector_embedding, "embedding_dim", lambda: 1024)
    with pytest.raises(RuntimeError, match=match):
        vector_client.get_or_create_collection(timeout=3.0)
    assert client.created == {} and kb_vector_state.VERIFIED_COLLECTION_DIM is None


def test_failed_write_forgets_cached_collection(monkeypatch):
    class Broken(FakeClient):
        def insert(self, **kwargs):
            raise RuntimeError("collection not found")

    monkeypatch.setattr(kb_vector_state, "ACTIVE_INDEX", "hnsw")
    monkeypatch.setattr(kb_vector_state, "COLLECTION_EXISTS", True)
    monkeypatch.setattr(kb_vector_state, "VERIFIED_COLLECTION_DIM", 8)

    with pytest.raises(RuntimeError):
        vector_client.insert(Broken(), [{"chunk_id": "x", "sparse_text": ""}])

    assert kb_vector_state.ACTIVE_INDEX is None
    assert kb_vector_state.COLLECTION_EXISTS is False
    assert kb_vector_state.VERIFIED_COLLECTION_DIM is None


def test_new_server_collection_uses_hnsw_partition_key_and_bm25(monkeypatch):
    install_fake_pymilvus(monkeypatch)
    client = FakeClient()
    monkeypatch.setattr(vector_client, "get_client", lambda: client)
    monkeypatch.setattr(vector_embedding, "embedding_dim", lambda: 8)

    vector_client.get_or_create_collection()

    schema, indexes, kwargs = client.created[CURRENT]
    assert schema.fields["kb_id"].get("is_partition_key") is True
    assert schema.fields["dense_embedding"]["dim"] == 8
    assert indexes.indexes["dense_embedding"]["index_type"] == "HNSW"
    assert indexes.indexes["parent_chunk_id"]["index_type"] == "INVERTED"
    assert kwargs["num_partitions"] == PARTITION_COUNT
    assert schema.fields["sparse_text"]["enable_analyzer"] is True
    assert schema.fields["sparse_text"]["analyzer_params"]["tokenizer"] == "jieba"
    assert schema.functions == [{
        "name": "sparse_text_bm25", "function_type": "BM25",
        "input_field_names": ["sparse_text"], "output_field_names": ["sparse_embedding"],
    }]
    assert indexes.indexes["sparse_embedding"]["metric_type"] == "BM25"
    assert kb_vector_state.VERIFIED_COLLECTION_DIM == 8






def _embedding_down(*_args, **_kwargs):
    raise ConnectionError("embedding down")


@pytest.mark.parametrize(
    "edit",
    [
        lambda: vector_indexing.upsert_question_rows("p1", ["q?"], "u", "kb", "doc", "t", 0),
        lambda: vector_indexing.reindex_chunk_content("p1", "new", [], "u", "kb", "doc", "t", 0),
    ],
    ids=["questions", "chunk"],
)
def test_edits_keep_old_rows_when_embedding_fails(monkeypatch, current_client, edit):
    monkeypatch.setattr(vector_embedding, "embed_batch", _embedding_down)
    monkeypatch.setattr(vector_embedding, "embed_text", _embedding_down)

    with pytest.raises(ConnectionError):
        edit()

    assert current_client.made("delete") == []


def test_new_rows_are_inserted_in_batches(current_client):
    vector_indexing.insert_rows([{"chunk_id": str(i), "sparse_text": ""} for i in range(250)])

    assert [len(c["data"]) for c in current_client.made("insert")] == [100, 100, 50]
    assert current_client.made("upsert") == []


@pytest.mark.parametrize(
    "call, expected",
    [
        (lambda: vector_indexing.delete_space_vectors('kb_"x'), 'kb_id == "kb_\\"x"'),
        (lambda: vector_indexing.delete_document_vectors("doc_abc"), 'document_id == "doc_abc"'),
        (
            lambda: vector_indexing.delete_document_vectors("doc_abc", "kb_1"),
            'kb_id == "kb_1" and document_id == "doc_abc"',
        ),
        (
            lambda: vector_indexing.delete_by_chunk("p1", "kb_1"),
            'kb_id == "kb_1" and parent_chunk_id == "p1"',
        ),
    ],
)
def test_deletes_are_not_owner_scoped_and_prune_by_space(current_client, call, expected):
    call()

    assert current_client.made("delete") == [{"collection_name": CURRENT, "filter": expected}]


def test_delete_skips_missing_collection(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(vector_client, "get_client", lambda: client)
    monkeypatch.setattr(
        vector_client, "get_or_create_collection",
        lambda **_: pytest.fail("deleting must not create the collection"),
    )

    vector_indexing.delete_document_vectors("doc_abc")

    assert client.made("delete") == []




ROW = {"chunk_id": "c", "content": "截断后的正文", "sparse_text": "事业单位的编制核定 [编办]"}


@pytest.mark.parametrize(
    "index, expected",
    [
        ("hnsw", {"chunk_id": "c", "content": ROW["content"], "sparse_text": ROW["sparse_text"]}),
        ("ivf", {"chunk_id": "c", "content": ROW["content"],
                 "sparse_embedding": kb_vector.text_to_sparse(ROW["sparse_text"])}),
        ("lite", {"chunk_id": "c", "content": ROW["content"]}),
    ],
)
def test_rows_are_shaped_for_each_collection_kind(index, expected):
    original = dict(ROW, sparse_embedding={1: 1.0})

    assert vector_client.adapt_rows([original], index=index) == [expected]
    assert original == dict(ROW, sparse_embedding={1: 1.0})  # caller's row untouched




@pytest.mark.parametrize(
    "index, expected",
    [
        ("hnsw", (["编制核定"], {"metric_type": "BM25"})),
        ("ivf", ([kb_vector.text_to_sparse("编制核定")], {"metric_type": "IP"})),
    ],
)
def test_sparse_query_matches_how_the_collection_was_indexed(monkeypatch, index, expected):
    monkeypatch.setattr(kb_vector_state, "ACTIVE_INDEX", index)

    assert vector_client.sparse_search_request("编制核定") == expected
