"""The API docs and the schema behind them open only for a signed-in user."""

import pytest
from fastapi.testclient import TestClient

from tests.http_support import session_boundary

PATHS = ("/openapi.json", "/docs", "/redoc")


@pytest.fixture
def clients():
    from api.app import app

    with session_boundary({"alice": {}}) as (signed_in, _):
        yield TestClient(app), signed_in["alice"]


@pytest.mark.parametrize("path", PATHS)
def test_anonymous_is_rejected(clients, path):
    anonymous, _ = clients
    response = anonymous.get(path)
    assert response.status_code == 401
    assert "/v1/" not in response.text


@pytest.mark.parametrize("path", PATHS)
def test_signed_in_user_can_open(clients, path):
    _, alice = clients
    assert alice.get(path).status_code == 200


@pytest.mark.parametrize("path", PATHS)
def test_api_prefix_is_guarded_too(path):
    """The in-process stand-in for nginx's /api stripping, around the real app."""
    from api.app import app
    from api.local_hosting import _LocalApiPrefixMiddleware

    bridged = _LocalApiPrefixMiddleware(app)
    with session_boundary({"alice": {}}) as (signed_in, _):
        assert TestClient(bridged).get(f"/api{path}").status_code == 401
        cookies = signed_in["alice"].cookies
        assert TestClient(bridged, cookies=cookies).get(f"/api{path}").status_code == 200


def test_schema_keeps_the_customisation(clients):
    _, alice = clients
    schema = alice.get("/openapi.json").json()
    assert "ApiResponseEnvelope" in schema["components"]["schemas"]
    # The docs routes stay out of the list they serve.
    assert not set(PATHS) & set(schema["paths"])
    assert 'url: \'/openapi.json\'' in alice.get("/docs").text
