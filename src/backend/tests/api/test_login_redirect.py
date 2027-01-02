"""The login ticket goes only to a page of the app itself."""

from dataclasses import replace
from urllib.parse import parse_qs, urljoin, urlsplit

import pytest
from api.routes.v1 import login
from core.foundation.config.settings import settings
from fastapi import FastAPI
from fastapi.testclient import TestClient

_SITE = "https://hug.example"
_SPOOFED = {
    "Origin": "https://evil.example",
    "Referer": "https://evil.example/x",
    "X-Forwarded-Host": "evil.example",
    "Host": "evil.example",
}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(login, "_try_local_login", lambda *_: {"user_center_id": "u1", "username": "alice"})
    monkeypatch.setattr(login, "_audit_local_login", lambda *_, **__: None)
    monkeypatch.setitem(vars(settings), "session", replace(settings.session, store_type="memory"))
    monkeypatch.setitem(vars(settings), "sso", replace(settings.sso, login_app_base=""))
    app = FastAPI()
    app.include_router(login.router)
    return TestClient(app)


def _landing(client, redirect, headers=None):
    """The address a browser on _SITE ends up at after signing in."""
    response = client.post(
        "/login",
        data={"username": "alice", "password": "x", "redirect": redirect},
        headers=headers or {},
        follow_redirects=False,
    )
    assert response.status_code == 303
    # Browsers treat a backslash in an http URL as a slash.
    return urlsplit(urljoin(f"{_SITE}/login", response.headers["location"].replace("\\", "/")))


@pytest.mark.parametrize(
    "redirect",
    [
        "https://evil.example/x", "//evil.example/x", "///evil.example", "////evil.example",
        "/\\evil.example", "\\\\evil.example", "/\t/evil.example", " //evil.example",
        "https:evil.example", "https:///evil.example", "https://hug.example@evil.example/",
        "https://hug.example//evil.example", "javascript:alert(1)", "http://[bad",
    ],
)
def test_ticket_never_leaves_the_site(client, redirect):
    page = _landing(client, redirect)
    assert (page.scheme, page.netloc) == ("https", "hug.example")
    assert "ticket" in parse_qs(page.query)


def test_request_headers_do_not_choose_the_host(client):
    assert _landing(client, "/c/chat_1", _SPOOFED).netloc == "hug.example"


@pytest.mark.parametrize(
    "redirect",
    [
        "/site/evil", "/site/evil/index.html", "/%73ite/evil", "///site/evil", "/.//site/evil", "/x/../site/evil",
        "/x/%2e%2e/site/evil", "/./site/evil", "/site%2fevil", "https://hug.example/site/evil",
        "/api/files/f1?inline=true", "/files/f1", "/v1/me", "/docs/manual/a.html", "/login",
    ],
)
def test_content_the_app_does_not_render_never_gets_the_ticket(client, redirect):
    assert _landing(client, redirect).path == "/"


@pytest.mark.parametrize("path", ["/", "/c/chat_1", "/site-list", "/projects/%E4%B8%AD"])
def test_app_pages_keep_their_path_query_and_fragment(client, path):
    page = _landing(client, f"{path}?tab=a%20b&empty=#part")
    query = parse_qs(page.query, keep_blank_values=True)
    assert (page.path, page.fragment, query["tab"], query["empty"]) == (path, "part", ["a b"], [""])
    assert len(query["ticket"]) == 1


def test_a_ticket_in_the_link_is_replaced(client):
    assert parse_qs(_landing(client, "/?ticket=planted").query)["ticket"] != ["planted"]


def test_configured_app_address_is_used(client, monkeypatch):
    monkeypatch.setitem(
        vars(settings), "sso", replace(settings.sso, login_app_base="https://app.example/")
    )
    page = _landing(client, "https://evil.example/c/1", _SPOOFED)
    assert (page.netloc, page.path) == ("app.example", "/c/1")


def test_registration_uses_the_same_rule(client, monkeypatch):
    from core.foundation.auth.accounts.local_users import LocalUserService, RegisterResult

    monkeypatch.setattr(login, "is_register_allowed", lambda: True)
    monkeypatch.setattr(
        LocalUserService, "register",
        lambda *_, **__: RegisterResult(
            ok=True, message="", user_info={"user_center_id": "u2", "username": "bob"}
        ),
    )
    response = client.post(
        "/register", data={"redirect": "https://evil.example/x"}, follow_redirects=False
    )
    assert response.headers["location"].startswith("/x?ticket=")
