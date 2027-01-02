"""Chat shares that carry tool-call records and output files.

Contract through HTTP: shares carry both by default, the server reads tool records and
files from the stored messages (never trusting the browser's copy), and a
visitor downloads a shared file with the link alone, only while the share is
open and only files frozen into it.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from api.middleware.error_handler import setup_error_handlers
from core.foundation.auth.backend import UserContext, get_current_user
from core.chat.sharing import store as share_store
from core.foundation.db.models import Artifact, ChatMessage, ChatSession, UserShadow
from core.foundation.infra.time import utc_now
from tests.db_support import share_factory
from tests.db_support import file_engine

LONG = "x" * 30_000


def _artifact(artifact_id, user_id, name, mime, *, deleted=False):
    return Artifact(
        artifact_id=artifact_id, chat_id="c1", user_id=user_id, type="document", title=name,
        filename=name, size_bytes=5, mime_type=mime, storage_key=f"artifacts/{artifact_id}",
        deleted_at=utc_now() if deleted else None,
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    from api.routes.v1.chat_share_files import router as files_router
    from api.routes.v1.chat_shares import router as shares_router

    engine = file_engine(tmp_path / 'share.db')
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        db.add_all([UserShadow(user_id="owner", username="Owner"),
                    UserShadow(user_id="other", username="Other")])
        db.add(ChatSession(chat_id="c1", user_id="owner", title="Report chat"))
        db.flush()
        db.add_all([
            _artifact("file_report", "owner", "report.pdf", "application/pdf"),
            _artifact("file_page", "owner", "page.html", "text/html"),
            _artifact("file_foreign", "other", "theirs.pdf", "application/pdf"),
            _artifact("file_gone", "owner", "old.pdf", "application/pdf", deleted=True),
            _artifact("file_unrelated", "owner", "elsewhere.pdf", "application/pdf"),
        ])
        db.add_all([
            ChatMessage(message_id="u1", chat_id="c1", chat_seq=1, role="user", content="make it"),
            ChatMessage(
                message_id="a1", chat_id="c1", chat_seq=2, role="assistant", content="Done.",
                thinking=[{"content": "private reasoning"}],
                tool_calls=[{
                    "tool_id": "t1", "tool_name": "make_report", "tool_args": {"topic": "q3"},
                    "result": {"file_id": "file_report", "text": LONG}, "status": "success",
                    "duration_ms": 12, "internal_trace": "do not share",
                    "sub_steps": [{"kind": "thinking", "text": "sub reasoning"},
                                  {"kind": "tool", "name": "search", "output": "hits"}],
                }, {
                    "tool_id": "t2", "tool_name": "render", "status": "success",
                    "result": '{"files": [{"file_id": "file_page"}, {"file_id": "file_foreign"},'
                              ' {"file_id": "file_gone"}]}',
                }],
                extra_data={"segments": [{"type": "thinking", "index": 0},
                                         {"type": "tool", "index": 0},
                                         {"type": "text", "text": "Done."},
                                         {"type": "tool", "index": 1}]},
            ),
        ])
        db.commit()

    class Storage:
        objects = {}

        def download(self, key, target):
            Path(target).write_bytes(self.objects.get(key, b"bytes"))

        def stat_object(self, key):
            return SimpleNamespace(size=len(self.objects[key])) if key in self.objects else None

        def copy_object(self, source, target):
            self.objects[target] = self.objects[source]

        def delete(self, key):
            self.objects.pop(key)

    storage = Storage()
    storage.objects = {}
    monkeypatch.setattr("api.routes.files.get_storage", lambda: storage)
    monkeypatch.setattr("core.workspace.files.storage.get_storage", lambda: storage)
    monkeypatch.setattr(share_store, "_use_memory_share_store", lambda: True)
    for name in ("_MEMORY_SHARE_PAYLOADS", "_MEMORY_SHARE_METADATA", "_MEMORY_SHARE_HISTORY"):
        monkeypatch.setattr(share_store, name, {})
    share_factory(monkeypatch, sessions)

    current = {"user": UserContext(user_id="owner", user_center_id="owner", username="Owner")}
    app = FastAPI()
    setup_error_handlers(app)
    app.include_router(shares_router)
    app.include_router(files_router)
    app.dependency_overrides[get_current_user] = lambda: current["user"]
    with TestClient(app) as client:
        yield client, current


def _share(client, **flags):
    body = {
        "chat_id": "c1",
        "items": [
            {"role": "user", "content": "make it", "message_id": "u1"},
            {"role": "assistant", "content": "Done.", "message_id": "a1",
             "file_ids": ["file_report", "file_page", "file_foreign", "file_gone",
                          "file_unrelated"]},
        ],
        **flags,
    }
    created = client.post("/v1/chat-shares", json=body)
    assert created.status_code == 201, created.text
    share_id = created.json()["data"]["share_id"]
    return share_id, client.get(f"/v1/chat-shares/{share_id}").json()["data"]


def test_turning_both_off_keeps_only_the_transcript(env):
    client, _ = env
    _, payload = _share(client, include_tool_calls=False, include_files=False)
    assistant = payload["items"][1]
    assert assistant["content"] == "Done."
    for key in ("tool_record", "files", "message_id", "file_ids"):
        assert key not in assistant


def test_share_carries_stored_tool_records_and_owned_live_files_by_default(env):
    client, _ = env
    _, payload = _share(client)
    files = payload["items"][1]["files"]
    assert [f["file_id"] for f in files] == ["file_report", "file_page"]
    assert files[0] == {"file_id": "file_report", "name": "report.pdf",
                        "mime_type": "application/pdf", "size": 5}
    record = payload["items"][1]["tool_record"]
    first, second = record["tool_calls"]
    assert first["tool_name"] == "make_report" and first["tool_args"] == {"topic": "q3"}
    assert first["duration_ms"] == 12 and second["tool_name"] == "render"
    # The stored result is complete; the share keeps a bounded copy of a huge string.
    assert first["result"]["text"].startswith("x" * 20_000)
    assert len(first["result"]["text"]) < len(LONG)
    # Unlisted runtime fields and every kind of thinking stay private.
    assert "internal_trace" not in first
    assert first["sub_steps"] == [{"kind": "tool", "name": "search", "output": "hits"}]
    assert [seg["type"] for seg in record["segments"]] == ["tool", "text", "tool"]
    assert "private reasoning" not in str(payload)
    assert "tool_record" not in payload["items"][0]


def test_extras_need_access_to_the_chat(env):
    client, current = env
    current["user"] = UserContext(user_id="other", user_center_id="other", username="Other")
    response = client.post("/v1/chat-shares", json={
        "chat_id": "c1",
        "items": [{"role": "assistant", "content": "Done.", "message_id": "a1"}],
    })
    assert response.status_code == 404


def test_visitor_downloads_shared_files_with_the_link_alone(env):
    client, current = env
    share_id, _ = _share(client)
    current["user"] = None  # the files route never asks who the visitor is

    pdf = client.get(f"/v1/chat-shares/{share_id}/files/file_report", params={"inline": True})
    assert pdf.status_code == 200 and pdf.content == b"bytes"
    assert pdf.headers["content-disposition"].startswith("inline")
    assert pdf.headers["x-content-type-options"] == "nosniff"

    # HTML always downloads: opened inline on the app's origin it would run as the app.
    page = client.get(f"/v1/chat-shares/{share_id}/files/file_page", params={"inline": True})
    assert page.status_code == 200
    assert page.headers["content-disposition"].startswith("attachment")

    for file_id in ("file_foreign", "file_unrelated", "file_gone"):
        assert client.get(f"/v1/chat-shares/{share_id}/files/{file_id}").status_code == 404


def test_link_keeps_the_version_it_was_shared_at(env):
    from core.foundation.config.environment import deployment_environment
    from core.foundation.db import engine
    from core.workspace.files.storage import get_storage

    client, _ = env
    key, objects = f"{deployment_environment()}/spaces/users/owner/files/report.pdf", get_storage().objects
    objects[key] = b"shared"
    with engine.SessionLocal() as db:
        db.get(Artifact, "file_report").storage_key = key
        db.commit()
    share_id, payload = _share(client)
    assert "storage_key" not in payload["items"][1]["files"][0]
    objects[key] = b"edited later"
    assert client.get(f"/v1/chat-shares/{share_id}/files/file_report").content == b"shared"
    assert client.delete(f"/v1/chat-shares/{share_id}").status_code == 200
    assert list(objects) == [key]


def test_revoking_or_losing_the_file_closes_the_download(env):
    client, current = env
    share_id, _ = _share(client)
    url = f"/v1/chat-shares/{share_id}/files/file_report"

    assert client.post(f"/v1/chat-shares/{share_id}/revoke").status_code == 200
    assert client.get(url).status_code == 404
    assert client.post(f"/v1/chat-shares/{share_id}/restore").status_code == 200
    assert client.get(url).status_code == 200

    from core.foundation.db.engine import SessionLocal

    with SessionLocal() as db:
        db.get(Artifact, "file_report").deleted_at = utc_now()
        db.commit()
    assert client.get(url).status_code == 404
    assert client.get("/v1/chat-shares/no-such-share/files/file_report").status_code == 404
