"""The evaluation control plane is not an ordinary chat capability."""
import pytest
from fastapi.testclient import TestClient
from tests.http_support import make_api_app, make_user


@pytest.fixture
def client(monkeypatch):
    from features.evaluation.api import evaluation_sandboxes as routes
    app = make_api_app(routes.router, user=make_user('eval-user', 'Evaluator'))
    monkeypatch.setenv("CONFIG_TOKEN", "control-secret")
    with TestClient(app) as client:
        yield client


def test_chat_credentials_alone_cannot_create_sandbox(client):
    response = client.post("/v1/evaluation/sandboxes", json={"image": "ageval-pkg:test"})
    assert response.status_code == 403


def test_control_token_is_required_even_when_supplied_wrong(client):
    response = client.post(
        "/v1/evaluation/sandboxes", json={"image": "ageval-pkg:test"},
        headers={"X-Evaluation-Control": "wrong"},
    )
    assert response.status_code == 403
    assert "control-secret" not in response.text


def test_control_schema_rejects_host_mounts_and_arbitrary_images(client):
    response = client.post(
        "/v1/evaluation/sandboxes",
        json={"image": "ubuntu:latest", "volumes": ["/:/host"]},
        headers={"X-Evaluation-Control": "control-secret"},
    )
    assert response.status_code == 422
