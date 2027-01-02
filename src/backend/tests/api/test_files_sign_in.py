"""Who may open /files/{id}: the owner and the link visitor it was made for; nobody unsigned."""

from contextlib import closing
from pathlib import Path

import pytest
from api.app import app
from api.routes import files as file_routes
from core.foundation.auth.scoped_access.public_identity import resolve_public_user
from core.chat.sharing import public_links as public
from core.chat.schemas import ChatRequest
from core.foundation.auth.scoped_access.agent_api import prepare_agent_api_request
from core.foundation.config.settings import settings
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import Artifact, UserAgent
from core.workspace.files.storage import factory
from core.workspace.files.storage.local import LocalStorageBackend
from fastapi.testclient import TestClient
from tests.http_support import session_boundary

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
BODY = b"owner only"
# Every way to read a file by its id; the first three are what this module is about.
READS = {
    "download": "/files/{id}",
    "presigned": "/files/{id}?mode=presigned",
    "preview": "/files/{id}/preview",
    "location": "/files/{id}/location",
    "archive": "/files/{id}/archive",
    "archive member": "/files/{id}/archive/member?path=a.txt",
    "archive member preview": "/files/{id}/archive/member/preview?path=a.docx",
}
SERVED = ["download", "presigned", "preview"]
served = pytest.mark.parametrize("read", SERVED)


def _seed(db):
    db.add(UserAgent(agent_id="agent", user_id="owner", owner_type="user", name="Assistant", description="Hi"))
    _artifact(db, "report")


def _artifact(db, ident, chat_id=None):
    db.add(
        Artifact(
            artifact_id=ident, user_id="owner", chat_id=chat_id, type="document", title=ident,
            filename=f"{ident}.docx", size_bytes=len(BODY), mime_type=DOCX, storage_key="docs/report.docx",
        )
    )


@pytest.fixture
def clients(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_TYPE", "local")
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
    storage = LocalStorageBackend()
    monkeypatch.setattr(factory.process_state(), "storage_instance", storage)
    storage.upload_bytes(BODY, "docs/report.docx")

    def pdf(source, file_id, convert):
        folder = tmp_path / "pdf"
        folder.mkdir(exist_ok=True)
        (folder / "report.pdf").write_bytes(b"%PDF " + Path(source).read_bytes())
        return str(folder / "report.pdf"), str(folder)

    monkeypatch.setattr(file_routes, "cached_office_pdf", pdf)
    users = {name: {} for name in ("owner", "visitor", "stranger")}
    with session_boundary(users, seed=_seed) as (signed_in, _):
        yield signed_in


def _assert_served(response, read):
    assert response.status_code == 200, response.text
    if read == "presigned":
        assert response.json()["filename"].endswith(".docx") and response.json()["url"]
    else:
        assert response.content == (BODY if read == "download" else b"%PDF " + BODY)


@pytest.mark.parametrize("cookie", [None, "expired-or-forged"])
@pytest.mark.parametrize("read", READS)
def test_without_a_valid_session_nothing_is_told_about_the_file(clients, read, cookie):
    with _unsigned(cookie) as client:
        known = client.get(READS[read].format(id="report"))
        unknown = client.get(READS[read].format(id="no-such-file"))
    assert (known.status_code, unknown.status_code) == (401, 401)
    ignored = {"trace_id", "timestamp"}
    assert {k: v for k, v in known.json().items() if k not in ignored} == {
        k: v for k, v in unknown.json().items() if k not in ignored
    }


def _unsigned(cookie):
    client = TestClient(app)
    if cookie:
        client.cookies.set(settings.session.cookie_name, cookie)
    return closing(client)


@served
def test_the_owner_opens_the_file_and_another_account_does_not(clients, read):
    url = READS[read].format(id="report")
    _assert_served(clients["owner"].get(url), read)
    denied = clients["stranger"].get(url)
    assert denied.status_code == 403
    assert BODY not in denied.content


@pytest.fixture
def link(clients, monkeypatch):
    """A public chat link of the owner's agent, and ``visitor``'s conversation with a file in it."""
    monkeypatch.setattr(
        "core.foundation.auth.capabilities.resolve_user_capabilities", lambda *_: {"can_use_api_key": True}
    )
    with SessionLocal() as db:
        token = public.create_link(db, "owner", "agents", "agent")["token"]
        visitor = resolve_public_user(db, token, "user:visitor")
        prepare_agent_api_request(
            db, visitor, ChatRequest(chat_id="visit", message="Hi", stream=True, agent_id="agent")
        )
        _artifact(db, "answer", chat_id="visit")
        db.commit()
    return {"x-public-chat": token}


@served
def test_a_link_visitor_opens_only_the_files_of_their_own_conversation(clients, link, read):
    answer, report = (READS[read].format(id=ident) for ident in ("answer", "report"))
    _assert_served(clients["visitor"].get(answer, headers=link), read)
    assert clients["visitor"].get(report, headers=link).status_code == 403
    assert clients["stranger"].get(answer, headers=link).status_code == 403
    with _unsigned(None) as anonymous:
        assert anonymous.get(answer, headers=link).status_code == 401
        assert anonymous.get(answer).status_code == 401
