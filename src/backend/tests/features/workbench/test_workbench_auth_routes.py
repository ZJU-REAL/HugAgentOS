"""Authenticated external launch and target-server exchange, through HTTP."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy.orm import sessionmaker

from api.app import app
from core.auth import session
from core.auth.backend import get_current_user
from core.config.settings import settings
from core.db.engine import get_db
from core.db.models import ContentBlock, UserShadow
from features.workbench import external_auth
from features.workbench.api import workbench, workbench_auth
from tests.clock_support import FakeClock
from tests.db_support import share_factory
from tests.features.workbench.test_workbench_external_routes import AUTH, BASE, client, create  # noqa: F401
from tests.http_support import make_user

KEY = "external:wb_reports"
CONFIG = BASE + "/admin/external-auth/" + KEY
EXCHANGE = BASE + "/external-auth/exchange"
SECRET = "target-server-secret-with-at-least-32-characters"
CALLBACK = "https://reports.example.org/callback"


def configure(client, key: str = KEY, **changes):
    body = {
        "revision": 0,
        "mode": "exchange",
        "audience": "reports",
        "callback": CALLBACK,
        "initiationUrl": "https://reports.example.org/login/workbench",
        "clientSecret": SECRET,
        **changes,
    }
    return client.put(BASE + "/admin/external-auth/" + key, headers=AUTH, json=body)


def _setup_exchange(client):
    assert create(client).status_code == 200
    assert configure(client).status_code == 200


def _seed_legacy_app(db_session):
    db_session.add(
        ContentBlock(
            id="app_config",
            payload={
                "apps": [
                    {"id": "old", "name": "Legacy", "enabled": True, "url": "https://reports.example.org/home"}
                ]
            },
        )
    )
    db_session.commit()


def _start_challenge(client, *, key: str = KEY, audience: str = "reports", state: str = "controlled-target-browser-state-1234567890"):
    response = client.post(BASE + "/applications/" + key + "/launch", json={})
    assert response.status_code == 200, response.text
    start_url = urlsplit(response.json()["data"]["target"]["url"])
    assert start_url._replace(fragment="").geturl() == "https://reports.example.org/login/workbench"
    intent = parse_qs(start_url.fragment)["intent"][0]
    pending = client.post(
        BASE + "/external-auth/challenges",
        headers={"Authorization": "Bearer " + SECRET},
        json={"applicationKey": key, "audience": audience, "callback": CALLBACK, "state": state, "intent": intent},
    )
    assert pending.status_code == 200, pending.text
    values = parse_qs(urlsplit(pending.json()["data"]["continueUrl"]).fragment)
    return values["challenge"][0], state


def launch(client, *, key: str = KEY, audience: str = "reports", state: str = "controlled-target-browser-state-1234567890"):
    challenge, state = _start_challenge(client, key=key, audience=audience, state=state)
    authorized = client.post(BASE + "/external-auth/authorize", json={"challenge": challenge, "state": state})
    assert authorized.status_code == 200, authorized.text
    url = urlsplit(authorized.json()["data"]["url"])
    assert url.query == ""
    query = parse_qs(url.fragment)
    return {
        "ticket": query["ticket"][0],
        "state": query["state"][0],
        "applicationKey": key,
        "audience": audience,
        "callback": CALLBACK,
    }


def redeem(client, body, secret=SECRET):
    return client.post(EXCHANGE, json=body, headers={"Authorization": "Bearer " + secret})


def test_target_can_redeem_once_and_config_never_returns_secret(client):
    assert create(client).status_code == 200
    saved = configure(client)
    assert saved.status_code == 200, saved.text
    assert SECRET not in saved.text and SECRET not in client.get(CONFIG, headers=AUTH).text
    body = launch(client)
    response = redeem(client, body)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["subject"] == "wb-user"
    assert response.headers["cache-control"] == "no-store"
    assert redeem(client, body).status_code == 401


def test_exchange_launch_rejects_cross_origin_json_and_errors_are_private(client):
    _setup_exchange(client)
    response = client.post(
        BASE + "/applications/" + KEY + "/launch",
        headers={"Origin": "https://evil.example.org"},
        json={},
    )
    assert response.status_code == 403 and response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "field,value",
    [
        ("audience", "other"),
        ("callback", "https://reports.example.org/other"),
        ("state", "x" * 43),
        ("applicationKey", "external:other"),
    ],
)
def test_wrong_binding_never_returns_identity(client, field, value):
    _setup_exchange(client)
    body = launch(client)
    original = dict(body)
    body[field] = value
    response = redeem(client, body)
    assert response.status_code in (401, 404)
    assert "wb-user" not in response.text and response.headers["cache-control"] == "no-store"
    if field != "applicationKey":
        assert redeem(client, original).status_code == 401


def test_unauthenticated_target_cannot_consume_ticket(client):
    _setup_exchange(client)
    body = launch(client)
    assert redeem(client, body, "wrong-target").status_code == 401
    assert redeem(client, body).status_code == 200


def test_default_thirty_second_expiry(client, monkeypatch):
    _setup_exchange(client)
    clock = FakeClock().install(monkeypatch, external_auth)
    body = launch(client)
    clock.advance(31)
    assert redeem(client, body).status_code == 401


def test_revocation_and_auth_rotation_reject_outstanding_tickets(client, db_session):
    _setup_exchange(client)
    body = launch(client)
    user = db_session.get(UserShadow, "wb-user")
    user.extra_data = {"allowed_apps": []}
    db_session.commit()
    assert redeem(client, body).status_code == 404
    user.extra_data = {}
    db_session.commit()
    body = launch(client)
    assert configure(client, revision=1).status_code == 200
    assert redeem(client, body).status_code == 401


def test_concurrent_target_exchange_has_exactly_one_winner(client, db_session, monkeypatch):
    _setup_exchange(client)
    body = launch(client)
    factory = sessionmaker(bind=db_session.get_bind())

    def database():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = database
    share_factory(monkeypatch, factory)
    barrier = Barrier(6)

    def exchange_once():
        barrier.wait()
        return redeem(client, body).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sorted(pool.map(lambda _: exchange_once(), range(6))) == [200, 401, 401, 401, 401, 401]


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.org/callback",
        "https://reports.example.org/callback#state",
        "https://reports.example.org/callback?token=secret",
        "//reports.example.org/callback",
    ],
)
def test_auth_callback_rejects_open_redirect_and_embedded_credentials(client, url):
    assert create(client).status_code == 200
    result = configure(client, callback=url)
    assert result.status_code == 422 and "secret" not in result.text


def test_shared_identity_launch_uses_targets_own_standard_login(client):
    assert create(client).status_code == 200
    response = configure(
        client, mode="shared_identity", callback="", audience="", clientSecret=None,
        initiationUrl="", loginUrl="https://reports.example.org/oidc/login",
        identityProvider="corporate-idp",
    )
    assert response.status_code == 200, response.text
    result = client.post(BASE + "/applications/" + KEY + "/launch", json={})
    assert result.json()["data"]["target"]["url"] == "https://reports.example.org/oidc/login"


def test_auth_config_cas_and_secret_redaction_in_validation_and_logs(client, caplog):
    _setup_exchange(client)
    assert configure(client).status_code == 409
    body = launch(client)
    assert redeem(client, body).status_code == 200
    invalid = configure(client, clientSecret=SECRET, unknown=SECRET)
    assert invalid.status_code == 422
    combined = invalid.text + caplog.text
    assert SECRET not in combined and body["ticket"] not in combined and body["state"] not in combined


def test_legacy_app_uses_explicit_target_adapter_without_host_token(client, db_session):
    _seed_legacy_app(db_session)
    legacy = "legacy:old"
    assert configure(client, key=legacy, audience="old").status_code == 200
    body = launch(client, key=legacy, audience="old", state="controlled-legacy-browser-state-1234567890")
    assert redeem(client, body).status_code == 200


def test_host_logout_invalidates_unredeemed_session_ticket(client, monkeypatch):
    monkeypatch.setattr(
        session, "settings", SimpleNamespace(session=replace(settings.session, store_type="memory"))
    )
    token = asyncio.run(
        session.create_session({"user_id": "wb-user", "user_center_id": "wb-user", "username": "Reader"})
    )
    client.cookies.set(settings.session.cookie_name, token)
    _setup_exchange(client)
    body = launch(client)
    assert client.post("/v1/auth/logout", json={}).status_code == 200
    assert redeem(client, body).status_code == 401


def test_unconfigured_legacy_login_is_explicitly_unavailable(client, db_session):
    _seed_legacy_app(db_session)
    response = client.post(BASE + "/applications/legacy:old/launch", json={})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "auth_configuration_required"
    assert (
        client.get(BASE + "/applications/legacy:old").json()["data"]["availability"]["reason"]
        == "auth_configuration_required"
    )
    # A reviewed independent target is enabled explicitly, without reusable tokens.
    configured = client.put(
        BASE + "/admin/external-auth/legacy:old", headers=AUTH, json={"revision": 0, "mode": "independent"}
    )
    assert configured.status_code == 200
    assert client.post(BASE + "/applications/legacy:old/launch", json={}).status_code == 200


def test_authorization_requires_authenticated_target_challenge(client):
    _setup_exchange(client)
    body = {
        "applicationKey": KEY, "audience": "reports", "callback": CALLBACK,
        "state": "x" * 43, "intent": "x" * 43,
    }
    assert client.post(BASE + "/external-auth/challenges", json=body).status_code == 401
    assert client.post(BASE + "/external-auth/authorize", json={"challenge": "x" * 43, "state": "x" * 43}).status_code == 401


def test_approved_distinct_frontend_origin_works_but_wildcard_does_not(client, monkeypatch):
    original = workbench_auth.settings
    monkeypatch.setattr(
        workbench_auth, "settings",
        SimpleNamespace(
            server=replace(original.server, cors_origins="https://frontend.example.org,*"),
            session=original.session,
        ),
    )
    assert create(client).status_code == 200
    assert (
        client.post(
            BASE + "/applications/" + KEY + "/launch",
            headers={"Origin": "https://frontend.example.org", "Sec-Fetch-Site": "cross-site"},
            json={},
        ).status_code
        == 200
    )
    assert (
        client.post(
            BASE + "/applications/" + KEY + "/launch",
            headers={"Origin": "https://evil.example.org"},
            json={},
        ).status_code
        == 403
    )


@pytest.mark.parametrize(
    "domain,url",
    [
        (None, "http://testserver:9000/app"),
        (".example.org", "https://reports.example.org/home"),
    ],
)
def test_external_target_cannot_receive_host_session_cookie(client, monkeypatch, domain, url):
    original = workbench.settings
    monkeypatch.setattr(
        workbench, "settings",
        SimpleNamespace(session=replace(original.session, cookie_domain=domain)),
    )
    app_decl = {
        "schemaVersion": "1.0.0", "id": "cookie_target", "title": "Target",
        "target": {"kind": "external", "mode": "browser", "url": url},
    }
    assert create(client, app_decl).status_code == 200
    result = client.post(BASE + "/applications/external:cookie_target/launch", json={})
    assert result.status_code == 409 and result.json()["detail"]["code"] == "host_cookie_scope_overlap"


def test_authorize_cannot_change_launch_user_or_original_session(client, db_session):
    _setup_exchange(client)
    challenge, state = _start_challenge(client, state="target-browser-account-switch-state-1234567890")
    db_session.add(UserShadow(user_id="wb-other", username="Other", extra_data={}))
    db_session.commit()
    app.dependency_overrides[get_current_user] = lambda: make_user("wb-other", "Other")
    result = client.post(BASE + "/external-auth/authorize", json={"challenge": challenge, "state": state})
    assert result.status_code == 409 and result.json()["detail"]["code"] == "launch_identity_mismatch"
