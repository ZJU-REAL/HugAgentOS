"""What an upload or a replaced file leaves in storage, and which locks it holds meanwhile."""
import uuid

import pytest
from core.foundation.db.engine import Base
from core.foundation.db.models import Artifact, ChatSession
from core.foundation.infra.exceptions import StorageError
from core.workspace.files.artifacts import service as artifact_service
from core.workspace.files.artifacts.names import free_artifact_name
from core.workspace.files.artifacts.text import ArtifactTextService
from core.workspace.files.storage.factory import process_state as storage_state
from features.knowledge.models import KBDocument, KBSpace
from sqlalchemy import event
from sqlalchemy.orm import Session
from tests.api import test_folder_upload as uploads
from tests.api.test_folder_upload import _session_db, _space_names, _team_limits, _upload

client = uploads.client


@pytest.fixture
def storage(client):
    return storage_state().storage_instance


def _objects(storage, prefix=""):
    root = storage.base_path
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and prefix in str(p))


def test_a_failed_row_leaves_nothing_behind(client, storage):
    def fail(session, *_):
        if any(isinstance(row, Artifact) for row in session.new):
            raise RuntimeError("connection lost")

    event.listen(Session, "before_flush", fail)
    try:
        assert _upload(client, "a.txt").status_code == 500
    finally:
        event.remove(Session, "before_flush", fail)
    assert _objects(storage) == []
    # The retry gets the plain name, not "a (1).txt".
    assert _upload(client, "a.txt").json()["name"] == "a.txt"


def test_a_failed_copy_into_the_space_leaves_no_row(client, storage, monkeypatch):
    def fail(*_args):
        raise StorageError(operation="copy", error="unreachable")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "copy_object", fail)
        assert _upload(client, "a.txt").status_code == 500
    assert _objects(storage) == []
    assert _session_db(client).query(Artifact).count() == 0


def test_a_rejected_upload_leaves_nothing_behind(client, storage, tmp_path):
    _team_limits(tmp_path, my_space_quota_mb=1)
    assert _upload(client, "a.bin", b"x" * (1024 * 1024 + 1)).status_code == 413
    assert _objects(storage) == []


def test_bytes_travel_without_the_accounts_row_lock(client, storage, monkeypatch):
    """Settings and every other new file of the account wait for that row."""
    from core.foundation.db import write_locks as folder

    held = []
    for name in ("upload_bytes", "copy_object"):
        real = getattr(storage, name)
        monkeypatch.setattr(storage, name, lambda *a, _real=real: (
            held.append(any(lock.locked() for lock in folder._SQLITE_LOCKS)), _real(*a))[1])
    first = _upload(client, "a.txt", upload_key=str(uuid.uuid4()))
    assert first.status_code == 200 and _upload(client, "a.txt").json()["name"] == "a (1).txt"
    assert held and not any(held)
    assert _space_names(client, "personal") == ["a (1).txt", "a.txt"]


def test_a_name_taken_while_the_bytes_travelled_is_numbered(client, storage, monkeypatch):
    real, rows = storage.copy_object, []

    def copy(source, destination):
        real(source, destination)
        if not rows:
            rows.append(Artifact(artifact_id="other", user_id="owner", type="other", title="a.txt", filename="a.txt",
                                 size_bytes=1, mime_type="text/plain", storage_key="elsewhere", extra_data={}))
            with _session_db(client) as db:
                db.add_all(rows)
                db.commit()

    monkeypatch.setattr(storage, "copy_object", copy)
    assert _upload(client, "a.txt").json()["name"] == "a (1).txt"
    assert _space_names(client, "personal") == ["a (1).txt"]


def test_numbered_names_are_picked_without_asking_for_each(client, storage):
    with _session_db(client) as db:
        db.add_all(Artifact(
            artifact_id=f"n{i}", user_id="owner", type="other", title="t", size_bytes=1, mime_type="text/plain",
            filename="a.txt" if i == 0 else f"a ({i}).txt", storage_key=f"n/{i}", extra_data={}) for i in range(60))
        db.commit()
        statements = []
        event.listen(db.get_bind(), "before_cursor_execute", lambda *a: statements.append(a[2]))
        assert free_artifact_name(db, "owner", {"user_folder_id": None}, "a.txt", set()) == "a (60).txt"
    assert len(statements) < 6


def test_someone_elses_chat_is_not_attached(client, storage):
    with _session_db(client) as db:
        db.add(ChatSession(chat_id="theirs", user_id="reader", title="private"))
        db.commit()
    file_id = _upload(client, "a.txt", chat_id="theirs").json()["file_id"]
    assert _session_db(client).get(Artifact, file_id).chat_id is None


@pytest.fixture
def every_table(client):
    """As in production: each table that stores an object key can be asked."""
    with _session_db(client) as db:
        Base.metadata.create_all(db.get_bind())


def _replace(client, how, file_id, content):
    if how == "upload":
        response = client.put(f"/v1/file/{file_id}", files={"file": ("a.txt", content)})
        assert response.status_code == 200, response.text
        return
    with _session_db(client) as db:
        service = ArtifactTextService(db)
        service.save(file_id, "owner", content.decode(), service.read(file_id, "owner")["revision"])


@pytest.mark.parametrize("how", ["upload", "editor"])
def test_replacing_a_file_drops_the_previous_object(client, storage, every_table, how):
    file_id = _upload(client, "a.txt", b"0").json()["file_id"]
    for content in (b"1", b"2", b"3"):
        _replace(client, how, file_id, content)
    key = _session_db(client).get(Artifact, file_id).storage_key
    assert storage.download_bytes(key) == b"3"
    assert _objects(storage, file_id) == [key]


@pytest.mark.parametrize("how", ["upload", "editor"])
def test_an_object_another_row_points_to_stays(client, storage, every_table, how):
    """A knowledge base document made from the file reads the same object."""
    file_id = _upload(client, "a.txt", b"0").json()["file_id"]
    with _session_db(client) as db:
        shared = db.get(Artifact, file_id).storage_key
        db.add(KBSpace(kb_id="kb", user_id="owner", name="kb"))
        db.flush()
        db.add(KBDocument(document_id="doc", kb_id="kb", title="a", filename="a.txt", size_bytes=1,
                          mime_type="text/plain", storage_key=shared))
        db.commit()
    _replace(client, how, file_id, b"1")
    assert storage.download_bytes(shared) == b"0"


def test_a_replacement_that_is_not_recorded_changes_nothing(client, storage):
    file_id = _upload(client, "a.txt", b"0").json()["file_id"]
    before = _objects(storage)

    def fail(session, *_):
        if any(isinstance(row, Artifact) for row in session.dirty):
            raise RuntimeError("connection lost")

    event.listen(Session, "before_flush", fail)
    try:
        with pytest.raises(RuntimeError):
            client.put(f"/v1/file/{file_id}", files={"file": ("a.txt", b"1")})
    finally:
        event.remove(Session, "before_flush", fail)
    assert _objects(storage) == before


def test_registered_originals_are_kept(client, storage):
    storage.upload_bytes(b"x", "artifacts/gen.txt")
    with _session_db(client) as db:
        artifact_service.discard_replaced(db, storage, "artifacts/gen.txt")
    assert storage.exists("artifacts/gen.txt")
