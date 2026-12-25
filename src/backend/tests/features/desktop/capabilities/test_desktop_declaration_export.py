"""Synthetic declaration export checks; no user configuration or credentials."""

import json

import pytest
from features.desktop.capabilities.dependency import _entries
from features.desktop.capability import entities, security, service as cap

DECLARATION = {
    "kind": "skill",
    "key": "writer",
    "required": False,
    "version_constraint": ">=2",
    "platforms": ["windows"],
}


def agent(data):
    return json.loads(entities._agent_files({"agent_id": "writer", "name": "Writer", **data})["agent.json"])


def plugin(data):
    return json.loads(
        entities._plugin_files({"install_id": "pack@user", "slug": "pack", "name": "Pack", **data})["plugin.json"]
    )




@pytest.mark.parametrize(
    "requirements",
    [
        [DECLARATION],
        {
            "dependencies": [DECLARATION],
            "platforms": ["windows"],
            "components": {"plugins": [{"id": "pack", "required": True}]},
        },
    ],
)
def test_agent_extra_retains_only_explicit_public_declarations(requirements):
    extra = {
        "version": "V2",
        "ontology_tags": ["writing"],
        "capability_requirements": requirements,
        "change_history": [{"body": "private-history"}],
        "custom_backend": {"url": "https://private.example", "header": "private-key"},
    }
    assert agent({"extra_config": extra})["extra_config"] == {
        key: extra[key] for key in ("version", "ontology_tags", "capability_requirements")
    }


def test_plugin_all_components_and_dependency_constraints_survive():
    fields = {
        "components": {
            "skills": [DECLARATION],
            "agents": ["writer"],
            "mcp": [{"id": "search", "required": True}],
            "plugins": [{"key": "child", "version": ">=1"}],
            "hooks": [{"id": "unknown", "required": True}],
        },
        "dependencies": [{"kind": "pip", "id": "python-docx", "version_constraint": ">=1"}],
        "platforms": ["windows"],
        "extensions": [{"id": "future-runtime", "required": True}],
    }
    result = plugin(fields)
    for key, value in fields.items():
        assert result[key] == value


def test_declaration_arbitrary_connection_payload_is_not_exported():
    dirty = {
        **DECLARATION,
        "headers": {"Authorization": "private-key"},
        "env": {"API_KEY": "private-key"},
        "url": "https://private.example",
    }
    result = plugin({
        "components": {"skills": [dirty]},
        "extensions": {"python_version": ">=3.11", "headers": {"Authorization": "private-key"}},
    })
    assert result["components"]["skills"] == [DECLARATION]
    assert result["extensions"]["python_version"] == ">=3.11"
    dumped = json.dumps(result)
    assert "private-key" not in dumped and "private.example" not in dumped






def test_optional_unknown_extension_remains_optional_without_executable_payload():
    result = agent({"extensions": {"future_hook": {"required": False, "script": "secret execution content"}}})
    assert result["extensions"] == {"future_hook": {"required": False}}
    assert _entries(result, "agent") == [{"id": "future_hook", "required": False, "kind": "unsupported_extension"}]


def test_declaration_edits_change_manifest_content_hash(monkeypatch):
    definition = {"agent_id": "writer", "name": "Writer", "dependencies": [dict(DECLARATION)]}
    monkeypatch.setattr(entities, "_user_agents", lambda uid: [definition])
    before = cap.build_user_agent_manifest("user", use_cache=False)
    definition["dependencies"][0]["version_constraint"] = ">=3"
    after = cap.build_user_agent_manifest("user", use_cache=False)
    assert before["entries"][0]["content_hash"] != after["entries"][0]["content_hash"]
    assert before["revision"] != after["revision"]




def test_invalid_declaration_returns_fixed_http_error(monkeypatch, capability_client):
    monkeypatch.setattr(security, "_known_cloud_secrets", lambda uid: set())
    monkeypatch.setattr(
        entities,
        "_user_agents",
        lambda uid: [{"agent_id": "writer", "name": "Writer", "dependencies": [{"id": {"private": "synthetic-secret"}}]}],
    )
    with capability_client() as client:
        response = client.get("/v1/desktop/capability/agents/writer/bundle")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "integrity_failed"
    assert "synthetic-secret" not in response.text
