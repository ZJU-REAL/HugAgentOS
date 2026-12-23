"""Identity authorization cannot be relaxed for legacy tokens or another request user."""

from pathlib import Path

import pytest
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import connectors, registry, skill_account
from features.desktop.capabilities.resolver import Candidate


@pytest.mark.parametrize(
    "state", [None, {"token": "dcap1.legacy.sig"}, {"token": "opaque"}, {"token": ""}]
)
def test_missing_or_legacy_token_never_authorizes_a_matching_identity(monkeypatch, state):
    monkeypatch.setattr(bridge_identity, "get_state", lambda: state)
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "a")
    assert not skill_account.account_authorized_for("a")


def test_cloud_authorization_requires_matching_request_user(monkeypatch):
    monkeypatch.setattr(bridge_identity, "get_state", lambda: {"token": "dcap2.test.sig"})
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "a")
    assert skill_account.account_authorized_for("a")
    assert not skill_account.account_authorized_for("b")
    assert not skill_account.account_authorized_for(None)


def test_connector_explicit_request_user_controls_only_that_users_preference(index_db, monkeypatch):
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "b")
    candidates = [
        Candidate(
            install_id="mcp:local:" + key,
            runtime_name="same",
            kind="mcp",
            profile="local",
            source="local",
            path=Path("<db>"),
        )
        for key in ("a", "b")
    ]
    for user in ("a", "b"):
        registry.set_preference("mcp", "same", "mcp:local:" + user, chosen_by=user)
    explicit = connectors.resolve_bindings(candidates, user_id="a")
    assert explicit.chosen["same"].install_id == "mcp:local:a"
    assert connectors.resolve_bindings(candidates).chosen["same"].install_id == "mcp:local:b"
