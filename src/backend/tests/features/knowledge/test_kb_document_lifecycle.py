"""What adding, editing and deleting a KB document leaves in the database, the storage and the vector store."""
from __future__ import annotations

import io
import time
from types import SimpleNamespace

import pytest

from core.foundation.auth.backend import UserContext
from core.foundation.db.models import Artifact, UserShadow
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError, ServiceUnavailableError
from core.foundation.infra.time import utc_now
from features.knowledge import index_queue, vector_indexing
from features.knowledge.api import kb_assets as asset_api
from features.knowledge.api import kb_operations as ops
from features.knowledge.models import KBAsset, KBChunk, KBDocument, KBSpace
from features.knowledge.request_models import UpdateChunkRequest
from features.knowledge.service import KBService
from tests.features.knowledge.kb_vector_support import kb_document

OWNER = "u1"


class _Storage:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def upload_bytes(self, content, key):
        self.objects[key] = content

    def download_bytes(self, key):
        return self.objects[key]

    def delete(self, key):
        self.objects.pop(key, None)


@pytest.fixture
def storage(monkeypatch):
    storage = _Storage()
    monkeypatch.setattr("core.workspace.files.storage.get_storage", lambda: storage)
    monkeypatch.setattr(ops, "get_storage", lambda: storage)
    monkeypatch.setattr(asset_api, "get_storage", lambda: storage)
    return storage


@pytest.fixture
def vectors(monkeypatch):
    calls = []
    for name in ("delete_document_vectors", "delete_space_vectors", "delete_by_chunk", "reindex_chunk_content",
                 "reindex_chunk_tags", "upsert_question_rows"):
        monkeypatch.setattr(vector_indexing, name, lambda *a, _name=name, **k: calls.append((_name, a, k)))
    return calls


@pytest.fixture
def db(db_session, storage, vectors):
    db_session.add_all([UserShadow(user_id=OWNER, username="owner"), UserShadow(user_id="admin", username="admin")])
    db_session.flush()
    db_session.add(KBSpace(kb_id="kb", user_id=OWNER, name="库", visibility="private"))
    db_session.commit()
    return db_session


def _add(db, storage, document_id="doc", **extra):
    document = kb_document(document_id, kb_id="kb")
    document.extra_data = extra
    db.add(document)
    db.flush()
    db.add_all([
        KBChunk(chunk_id=f"{document_id}-c", kb_id="kb", document_id=document_id, chunk_index=0, content="机密"),
        KBAsset(asset_id=f"{document_id}-a", kb_id="kb", document_id=document_id, storage_key=f"{document_id}.png"),
    ])
    space = db.get(KBSpace, "kb")
    space.document_count = (space.document_count or 0) + 1
    space.total_size_bytes = (space.total_size_bytes or 0) + 1
    db.commit()
    storage.objects.update({document.storage_key: b"original", f"{document_id}.png": b"image"})
    return document


def _artifact(db, storage, size=3):
    db.add(Artifact(
        artifact_id="art", user_id=OWNER, type="document", title="t", filename="t.txt", size_bytes=size,
        mime_type="text/plain", storage_key="space/t.txt",
    ))
    db.commit()
    storage.objects["space/t.txt"] = b"abc"


def test_deleting_a_document_removes_its_text_images_and_file(db, storage, vectors):
    _add(db, storage)
    assert KBService(db).delete_document("doc", OWNER)
    assert storage.objects == {}
    assert db.query(KBChunk).count() == db.query(KBAsset).count() == 0
    assert vectors == [("delete_document_vectors", ("doc", "kb"), {})]
    assert KBService(db).delete_document("doc", OWNER) is False
    space = db.get(KBSpace, "kb", populate_existing=True)
    assert (space.document_count, space.total_size_bytes) == (0, 0)


def test_deleting_a_document_keeps_the_file_that_belongs_to_my_space(db, storage):
    _artifact(db, storage)
    added = KBService(db).add_artifact_to_space("art", OWNER, "kb")
    assert KBService(db).delete_document(added["document_id"], OWNER)
    assert "space/t.txt" in storage.objects


def test_a_file_two_documents_share_goes_with_the_last_one(db, storage):
    _add(db, storage)
    _add(db, storage, "twin").storage_key = "doc"
    db.commit()
    KBService(db).delete_document("doc", OWNER)
    assert "doc" in storage.objects
    KBService(db).delete_document("twin", OWNER)
    assert "doc" not in storage.objects


def test_leftovers_of_documents_deleted_earlier_cannot_be_read(db, storage, monkeypatch):
    """旧版本删除时只打标记，分块和图片都还在库里。"""
    _add(db, storage)
    _add(db, storage, "live")
    db.get(KBDocument, "doc").deleted_at = utc_now()
    db.commit()
    monkeypatch.setattr("features.knowledge.api.kb_helpers.can_read_space", lambda *_a: True)

    def listed(document_id=None):
        page = ops.list_local_chunks_response(db, kb_id="kb", document_id=document_id, page=1, page_size=20)
        return [item["chunk_id"] for item in page["data"]["items"]]

    assert listed() == ["live-c"] and listed("doc") == []
    with pytest.raises(ResourceNotFoundError):
        ops.update_local_chunk_response(
            db, kb_id="kb", chunk_id="doc-c", user_id=OWNER, request=UpdateChunkRequest(content="x"))
    user = UserContext(user_id=OWNER, user_center_id=OWNER, username="owner")
    assert asset_api.get_kb_asset("live-a", user, db).body == b"image"
    with pytest.raises(ResourceNotFoundError):
        asset_api.get_kb_asset("doc-a", user, db)


def test_adding_a_space_file_queues_it_once(db, storage):
    _artifact(db, storage)
    service = KBService(db)
    added = service.add_artifact_to_space("art", OWNER, "kb")
    assert service.add_artifact_to_space("art", OWNER, "kb")["already_exists"]
    claimed = index_queue.claim_next(db, "w")
    assert claimed["document_id"] == added["document_id"] and claimed["index_modes"] == ["rag"]
    assert index_queue.claim_next(db, "w") is None
    assert db.get(KBSpace, "kb", populate_existing=True).document_count == 1


def test_the_route_leaves_indexing_to_the_queue():
    """路由再自己跑一遍，就会和 worker 各写一套分块。"""
    import inspect

    from api.routes.v1 import artifacts

    assert "background_tasks" not in inspect.signature(artifacts.add_artifact_to_knowledge_base).parameters


def test_an_empty_space_file_is_refused_with_a_reason(db, storage):
    _artifact(db, storage, size=0)
    with pytest.raises(BadRequestError, match="空"):
        KBService(db).add_artifact_to_space("art", OWNER, "kb")


def test_space_files_show_which_knowledge_bases_use_them(db, storage):
    from api.routes.v1.artifacts import _collect_artifact_kb_usage

    _artifact(db, storage)
    _add(db, storage)
    KBService(db).add_artifact_to_space("art", OWNER, "kb")
    assert _collect_artifact_kb_usage(db, OWNER, ["art", "other"]) == {
        "art": [{"kb_id": "kb", "name": "库"}], "other": [],
    }


def _upload(db, **fields):
    form = {"title": None, "metadata": None, "indexing_config": None, "chunk_method": None, **fields}
    return ops.upload_kb_document_response(
        db, kb_space=db.get(KBSpace, "kb"), owner_user_id=OWNER,
        file=SimpleNamespace(filename="a.txt", file=io.BytesIO(b"hello")), **form)


@pytest.mark.parametrize("field", ["metadata", "indexing_config"])
def test_bad_upload_parameters_leave_nothing_behind(db, storage, field):
    with pytest.raises(BadRequestError):
        _upload(db, **{field: "{not json"})
    assert storage.objects == {} and db.query(KBDocument).count() == 0


def test_an_upload_is_queued_with_its_parameters_from_the_start(db, storage):
    from sqlalchemy import event

    states = []

    @event.listens_for(db, "after_flush")
    def look(session, _context):
        states.extend(
            (o.indexing_status, bool((o.extra_data or {}).get("indexing_params")))
            for o in session.identity_map.values() if isinstance(o, KBDocument))

    committed = []
    event.listen(db, "after_commit", lambda _s: committed.append(states[-1] if states else None))
    _upload(db, indexing_config='{"parent_chunk_size": 300}')
    assert (index_queue.STATUS_QUEUED, True) in committed
    assert (index_queue.STATUS_QUEUED, False) not in committed
    assert index_queue.claim_next(db, "w")["indexing_config"] == {"parent_chunk_size": 300}


def test_a_failed_upload_does_not_leave_the_file(db, storage, monkeypatch):
    monkeypatch.setattr(KBService, "upload_document", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("db")))
    with pytest.raises(RuntimeError):
        _upload(db)
    assert storage.objects == {}


def test_reindex_clears_everything_before_the_document_can_be_claimed(db, storage, monkeypatch):
    _add(db, storage)
    order = []
    monkeypatch.setattr(vector_indexing, "delete_document_vectors", lambda *_a: order.append(
        db.query(KBDocument.indexing_status).filter_by(document_id="doc").scalar()))
    ops.reindex_kb_document_response(db, kb_space=db.get(KBSpace, "kb"), document_id="doc", user_id="admin", request=None)
    assert order == ["completed"]
    assert db.query(KBChunk).count() == db.query(KBAsset).count() == 0
    assert list(storage.objects) == ["doc"]
    assert index_queue.claim_next(db, "w")["user_id"] == OWNER


def test_editing_a_chunk_indexes_it_for_the_owner(db, storage, vectors):
    _add(db, storage)
    ops.update_local_chunk_response(
        db, kb_id="kb", chunk_id="doc-c", user_id="admin", request=UpdateChunkRequest(content="新内容", tags=["t"]))
    ((name, _args, row),) = vectors
    assert name == "reindex_chunk_content" and (row["user_id"], row["content"]) == (OWNER, "新内容")
    chunk = db.get(KBChunk, "doc-c")
    assert (chunk.content, chunk.tags) == ("新内容", ["t"])


def test_a_chunk_is_not_saved_when_its_vectors_cannot_be(db, storage, monkeypatch):
    _add(db, storage)

    def boom(**_kwargs):
        raise ConnectionError("milvus down")

    monkeypatch.setattr(vector_indexing, "reindex_chunk_content", boom)
    with pytest.raises(ServiceUnavailableError):
        ops.update_local_chunk_response(
            db, kb_id="kb", chunk_id="doc-c", user_id=OWNER, request=UpdateChunkRequest(content="新内容"))
    assert db.get(KBChunk, "doc-c", populate_existing=True).content == "机密"


def test_a_wiki_only_space_edits_chunks_without_a_vector_store(db, storage, vectors):
    _add(db, storage)
    db.get(KBSpace, "kb").extra_data = {"index_modes": ["wiki"]}
    db.commit()
    ops.update_local_chunk_response(
        db, kb_id="kb", chunk_id="doc-c", user_id=OWNER, request=UpdateChunkRequest(content="新内容"))
    assert vectors == [] and db.get(KBChunk, "doc-c").content == "新内容"


@pytest.mark.parametrize("commit", [True, False])
def test_deleting_a_user_clears_their_knowledge_without_loading_it(db, storage, vectors, commit):
    from sqlalchemy import event

    _add(db, storage)
    _artifact(db, storage)
    KBService(db).add_artifact_to_space("art", OWNER, "kb")
    db.expunge_all()
    loaded = []
    def note(*_a):
        loaded.append(1)

    event.listen(KBChunk, "load", note)
    db.query(Artifact).delete()
    db.delete(db.get(UserShadow, OWNER))
    db.flush()
    event.remove(KBChunk, "load", note)
    assert db.query(KBSpace).count() == db.query(KBDocument).count() == db.query(KBChunk).count() == 0
    assert loaded == []
    if not commit:
        db.rollback()
        assert db.query(KBChunk).count() == 1
        db.commit()
        time.sleep(0.1)
        assert "doc" in storage.objects and vectors == []
        return
    db.commit()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not vectors:  # the background cleanup
        time.sleep(0.01)
    assert vectors == [("delete_space_vectors", ("kb",), {})]
    assert list(storage.objects) == ["space/t.txt"]
