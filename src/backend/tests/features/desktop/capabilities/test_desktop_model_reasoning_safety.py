"""Model synchronization must distinguish reasoning labels from credentials."""

import pytest
from core.models import config as model_config
from core.models.repository import assign_role, create_provider
from features.desktop.capability import credentials, models, security
from features.desktop.capability import service as cap
from sqlalchemy.orm import sessionmaker


def _chat_provider(db, display_name, model_name, api_key, **fields):
    return create_provider(
        db,
        display_name=display_name,
        provider_type="chat",
        provider="openai",
        base_url="https://fixture.example/v1",
        api_key=api_key,
        model_name=model_name,
        **fields,
    )


@pytest.fixture
def model_cloud(monkeypatch, db_session, capability_client):
    factory = sessionmaker(bind=db_session.get_bind())
    monkeypatch.setattr(security, "SessionLocal", factory)
    monkeypatch.setattr(models, "SessionLocal", factory)
    monkeypatch.setattr(model_config, "SessionLocal", factory)
    monkeypatch.setattr(security, "_user_capability_configs", lambda *a, **k: ([], [], {}))
    cap.invalidate_model_gateway_cache()
    with capability_client("fixture-user") as client:
        yield db_session, client


def test_reasoning_levels_survive_model_sync_and_followup_role(model_cloud):
    db, client = model_cloud
    extra = {
        "supports_reasoning_effort": True,
        "reasoning_effort_levels": [
            {"key": "low", "value": "low"},
            {"key": "medium", "value": "medium"},
            {"key": "high", "value": "high"},
            {"key": "xhigh", "value": "xhigh"},
            {"key": "max", "value": 100},
        ],
        "default_reasoning_effort": "low",
    }
    reasoning = _chat_provider(db, "Reasoning", "fixture-model", "synthetic-model-credential", extra_config=extra)
    auxiliary = _chat_provider(db, "Auxiliary", "auxiliary-model", "synthetic-other-credential")
    assert assign_role(db, "followup", auxiliary.provider_id)
    response = client.get("/v1/desktop/capability/models")
    assert response.status_code == 200, response.text
    manifest = response.json()["data"]
    assert len(manifest["providers"]) == 2
    exported = next(p for p in manifest["providers"] if p["provider_id"] == reasoning.provider_id)
    assert exported["extra_config"] == extra
    assert manifest["role_assignments"] == [
        {"role_key": "followup", "provider_id": auxiliary.provider_id}
    ]
    assert "withheld" not in manifest
    assert "synthetic-model-credential" not in response.text








def _levels(level):
    return {"extra_config": {"reasoning_effort_levels": [level]}}


@pytest.mark.parametrize(
    "config, secret",
    [
        ({"api_key": "low"}, "low"),
        ({"headers": {"X-Private-Key": "low"}}, "low"),
        (_levels({"key": "low", "api_key": "low"}), "low"),
        (_levels({"key": "low", "settings": {"key": "low"}}), "low"),
        (_levels({"key": "synthetic-secret"}), "synthetic-secret"),
    ],
)
def test_real_keys_remain_credentials_in_model_config(config, secret):
    assert secret in credentials._secrets_from_config(config, model_config=True)


def test_reasoning_label_is_exempt_only_in_model_config():
    config = _levels({"key": "low", "value": "low"})
    assert "low" in credentials._secrets_from_config(config)
    assert "low" not in credentials._secrets_from_config(config, model_config=True)


def test_real_short_credential_in_followup_role_still_returns_422(model_cloud):
    db, client = model_cloud
    _chat_provider(db, "Credential owner", "credential-owner", "low")
    followup = _chat_provider(db, "Auxiliary", "other-model", "synthetic-other-credential")
    assert assign_role(db, "followup", followup.provider_id)
    response = client.get("/v1/desktop/capability/models")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "integrity_failed"


def test_real_credential_in_reasoning_value_is_withheld(model_cloud):
    db, client = model_cloud
    secret = "synthetic-real-model-key"
    _chat_provider(db, "Safe", "safe-model", secret)
    leaking = _chat_provider(
        db, "Leaking", "leaking-model", "synthetic-other-key", extra_config={
            "supports_reasoning_effort": True,
            "reasoning_effort_levels": [{"key": "low", "value": secret}],
            "default_reasoning_effort": "low",
        }
    )
    response = client.get("/v1/desktop/capability/models")
    assert response.status_code == 200
    assert secret not in response.text
    assert response.json()["data"]["withheld"] == [
        {"provider_id": leaking.provider_id, "fields": ["extra_config"]}
    ]


