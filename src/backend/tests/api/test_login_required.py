"""Nobody is signed in without a credential, and the removed mock mode cannot come back by config."""

import pytest
from api.app import app
from core.foundation.config.identity_settings import AuthSettings, SSOSettings
from fastapi.testclient import TestClient
from tests.http_support import session_auth

_PATHS = ("/v1/me", "/v1/chats", "/v1/memories", "/v1/projects")


@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer mock_token"}, {"Authorization": "Bearer someone"}],
    ids=["anonymous", "former-mock-token", "unverified-bearer"],
)
def test_user_routes_need_a_login(path, headers):
    with session_auth():
        assert TestClient(app).get(path, headers=headers).status_code == 401


@pytest.mark.parametrize("path", ["/mock-sso/login", "/mock-sso/login?auto=0"])
def test_mock_sso_pages_are_gone(path):
    assert TestClient(app).get(path).status_code == 404


def test_login_page_has_no_password_free_shortcut():
    response = TestClient(app).get("/login?auto=0", follow_redirects=False)
    assert response.status_code == 200 and "ticket=" not in response.text


def test_auth_mode_defaults_to_session_and_rejects_the_removed_mode(monkeypatch):
    for unset in (None, ""):
        monkeypatch.delenv("AUTH_MODE", raising=False) if unset is None else monkeypatch.setenv("AUTH_MODE", unset)
        assert AuthSettings().mode == "session"
    monkeypatch.setenv("AUTH_MODE", " Remote ")
    assert AuthSettings().mode == "remote"
    for unsupported in ("mock", "sesion"):
        monkeypatch.setenv("AUTH_MODE", unsupported)
        with pytest.raises(ValueError, match="AUTH_MODE.*session"):
            AuthSettings()


def test_old_mock_login_settings_lead_to_the_real_login_page(monkeypatch):
    monkeypatch.setenv("SSO_LOGIN_MODE", "mock")
    monkeypatch.setenv("SSO_MOCK_ENABLED", "true")
    monkeypatch.setenv("SSO_LOGIN_URL", "")
    assert SSOSettings().effective_login_url == "/login"
