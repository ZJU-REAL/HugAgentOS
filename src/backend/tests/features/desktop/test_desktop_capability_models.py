"""桌面模型清单与网关授权：只下发模型拓扑，凭据留在云端。"""

from __future__ import annotations
from tests.features.desktop.index_fixtures import _capability_index

import asyncio

from core.models.repository import assign_role, create_provider
from features.desktop.capability import service as cap
from features.desktop.capability import configs as configs
from features.desktop.capability import models as models
from features.desktop.capability import security as security
from core.models import config as model_config
from sqlalchemy.orm import sessionmaker


def _use_test_database(monkeypatch, db_session):
    factory = sessionmaker(bind=db_session.get_bind())
    monkeypatch.setattr(security, "SessionLocal", factory)
    monkeypatch.setattr(models, "SessionLocal", factory)
    monkeypatch.setattr(model_config, "SessionLocal", factory)
    monkeypatch.setattr(security, "_user_capability_configs", lambda *a, **k: ([], [], {}))
    monkeypatch.setattr(configs, "SessionLocal", factory)
    # A different database: drop the process-level authorization snapshots.
    cap.invalidate_model_gateway_cache()
    with configs._effective_lock:
        configs._effective_cache.clear()


def _allow_model_switch(monkeypatch, allowed):
    monkeypatch.setattr(
        "core.foundation.auth.model_selection.user_can_switch_model", lambda _db, _uid: allowed
    )


def _chat_provider(db_session, display_name, model_name, api_key, **fields):
    fields = {"provider": "openai", "base_url": "https://model.example/v1", **fields}
    return create_provider(
        db_session,
        display_name=display_name,
        provider_type="chat",
        api_key=api_key,
        model_name=model_name,
        **fields,
    )


def _keyless_provider(db_session):
    return _chat_provider(
        db_session,
        "Keyless Vision",
        "deepseekv4-flash",
        "deepseekv4-flash",
        provider="openai_compatible",
        base_url="http://192.0.2.10:1029/v1",
    )


def test_model_manifest_contains_no_upstream_credentials(monkeypatch, db_session):
    _use_test_database(monkeypatch, db_session)
    _allow_model_switch(monkeypatch, False)
    assigned = _chat_provider(
        db_session,
        "Private DeepSeek",
        "deepseek-private",
        "never-send-this-key",
        provider="openai_compatible",
        base_url="http://192.0.2.10:1029/v1",
        extra_config={"context_length": 131072, "custom_secret": "also-private"},
    )
    unassigned = _chat_provider(db_session, "Unassigned", "unassigned-model", "another-secret")
    assert assign_role(db_session, "main_agent", assigned.provider_id)

    manifest = cap.build_user_model_manifest("user-1")

    assert manifest["version"] == 1
    assert {p["provider_id"] for p in manifest["providers"]} == {
        assigned.provider_id,
        unassigned.provider_id,
    }
    provider = next(p for p in manifest["providers"] if p["provider_id"] == assigned.provider_id)
    assert "base_url" not in provider
    assert "api_key" not in provider
    assert "custom_secret" not in provider["extra_config"]
    assert provider["extra_config"]["context_length"] == 131072
    assert manifest["role_assignments"] == [
        {"role_key": "main_agent", "provider_id": assigned.provider_id}
    ]
    for item in manifest["providers"]:
        assert "base_url" not in item
        assert "api_key" not in item


def test_gateway_stream_secrets_exclude_the_target_model_name_but_keep_real_keys(
    monkeypatch, db_session
):
    """网关转发这条模型的输出时，每个流式分片都带 model 字段；模型名不是机密，
    不能因此把整段回复拦成 upstream content blocked。真实密钥仍被屏蔽。"""
    _use_test_database(monkeypatch, db_session)
    keyless = _keyless_provider(db_session)
    _chat_provider(db_session, "Other", "other-model", "sk-other-real-key-7d2c")
    target = {
        "url": "http://192.0.2.10:1029/v1/chat/completions",
        "api_key": keyless.api_key,
        "model_name": keyless.model_name,
    }

    secrets = cap.gateway_stream_secrets("user-1", target)

    assert "deepseekv4-flash" not in secrets
    assert "sk-other-real-key-7d2c" in secrets
    chunks = [b'data: {"model":"deepseekv4-flash","choices":[{"delta":{"content":"hi"}}]}\n\n']

    async def upstream():
        for chunk in chunks:
            yield chunk

    async def collect():
        return [c async for c in cap.guard_capability_stream(upstream(), secrets)]

    assert b"".join(asyncio.run(collect())) == b"".join(chunks)


def test_model_manifest_withholds_only_the_provider_that_would_leak_a_real_credential(
    monkeypatch, db_session
):
    """另一条模型的真实密钥出现在某模型的展示名里：只扣留这一条并点名字段，其余照常下发。

    api_key 与 model_name 字面相同的模型不算泄密（生产上 main_agent 就绑在这种配置上）。"""
    _use_test_database(monkeypatch, db_session)
    _allow_model_switch(monkeypatch, False)
    healthy = _chat_provider(db_session, "Healthy", "healthy-model", "sk-real-secret-value-9f3a")
    keyless = _keyless_provider(db_session)
    leaking = _chat_provider(
        db_session,
        "Notes sk-real-secret-value-9f3a",
        "leaky-model",
        "sk-other-secret",
        base_url="https://other.example/v1",
    )
    assert assign_role(db_session, "main_agent", keyless.provider_id)
    assert assign_role(db_session, "vision", leaking.provider_id)

    manifest = cap.build_user_model_manifest("user-1")

    assert {p["provider_id"] for p in manifest["providers"]} == {
        healthy.provider_id,
        keyless.provider_id,
    }
    assert manifest["withheld"] == [
        {"provider_id": leaking.provider_id, "fields": ["display_name"]}
    ]
    assert manifest["role_assignments"] == [
        {"role_key": "main_agent", "provider_id": keyless.provider_id}
    ]
    assert cap.guard_capability_content("user-1", manifest) is manifest


def test_model_gateway_target_is_role_or_user_switch_allowlisted(monkeypatch, db_session):
    _use_test_database(monkeypatch, db_session)
    protocol = {"extra_config": {"api_protocol": "chat_completions"}}
    assigned = _chat_provider(
        db_session,
        "Assigned chat",
        "assigned-model",
        "cloud-only-key",
        provider="openai_compatible",
        base_url="http://192.0.2.10:1029/v1/",
        **protocol,
    )
    selectable = _chat_provider(
        db_session, "Selectable chat", "selectable-model", "selectable-key", **protocol
    )
    embedding = create_provider(
        db_session,
        display_name="Unassigned embedding",
        provider_type="embedding",
        base_url="https://models.example/v1",
        api_key="embedding-key",
        model_name="embed-model",
    )
    assert assign_role(db_session, "main_agent", assigned.provider_id)

    _allow_model_switch(monkeypatch, False)
    target = cap.resolve_model_gateway_target("user-1", assigned.provider_id)
    assert target == {
        "url": "http://192.0.2.10:1029/v1/chat/completions",
        "api_key": "cloud-only-key",
        "model_name": "assigned-model",
        "provider_type": "chat",
        "path": "chat/completions",
    }
    assert cap.resolve_model_gateway_target("user-1", selectable.provider_id) is None
    assert cap.resolve_model_gateway_target("user-1", embedding.provider_id) is None

    _allow_model_switch(monkeypatch, True)
    assert (
        cap.resolve_model_gateway_target("user-1", selectable.provider_id)["path"]
        == "chat/completions"
    )
