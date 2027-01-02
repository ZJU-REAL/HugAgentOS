"""A saved artifact resolves through its file reference and downloads from /files/{file_id}."""

from pathlib import Path

import core.workspace.files.artifacts.store as store
import pytest
from api.routes.files import download_file
from core.workspace.files.artifacts.refs import extract_file_refs, resolve_artifact_storage_key
from fastapi import BackgroundTasks, HTTPException
from tests.http_support import make_user

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def test_saved_artifact_is_referenced_and_downloaded(tmp_path, monkeypatch, db_session):
    monkeypatch.setenv("STORAGE_TYPE", "local")
    monkeypatch.setattr(store, "_STORE_DIR", tmp_path / "artifacts")
    saved = store.save_artifact_bytes(
        content=b"demo", name="demo.docx", mime_type=DOCX, extension="docx",
        metadata={"user_id": "alice"},
    )
    file_id = saved["file_id"]
    placeholder = f"artifacts/{file_id}"
    assert resolve_artifact_storage_key(file_id, placeholder) == saved["storage_key"]
    described = {key: saved[key] for key in ("file_id", "name", "mime_type", "size")}
    [ref] = extract_file_refs({**described, "url": f"/files/{file_id}"})
    assert ref["storage_key"] == saved["storage_key"]

    def download(ident):
        options = {"mode": "direct", "inline": False, "user": make_user("alice"), "db": db_session}
        return download_file(ident, BackgroundTasks(), **options)

    assert Path(str(download(file_id).path)).read_bytes() == b"demo"
    with pytest.raises(HTTPException) as error:
        download("missing-id")
    assert error.value.status_code == 404
