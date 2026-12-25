"""First-login readiness must cover every capability kind and revision."""
from features.desktop.bridge import client as bridge_client
from features.desktop.bridge import client_state as bridge_client_state
from features.desktop.bridge import identity as bridge_identity
from features.desktop.bridge import status as bridge_status
from contextlib import nullcontext
import pytest
from features.desktop.bridge import skills as desktop_cloud_skills, bundles as desktop_cloud_bundles
from features.desktop.capabilities.paths import revision_for_hash


def _row(state="ready", revision=None):
    digest = "a" * 64
    return {"enabled": True, "state": state, "content_hash": digest,
            "resolved_revision": revision or revision_for_hash(digest)}


@pytest.fixture
def sync(monkeypatch):
    """A signed-in process whose three package manifests hold the given state."""
    def arrange(rows, *, other=None, error=None, **client_state):
        group = {"revision": "revision", "installations": rows, "last_error": error}
        other = {**group, "installations": [], "last_error": None, **(other or {})}
        monkeypatch.setattr(bridge_identity, 'get_state', lambda: {"account": "current"})
        monkeypatch.setattr(bridge_identity, 'account_scope', lambda _: nullcontext())
        monkeypatch.setattr(bridge_identity, 'require_current_account', lambda _: None)
        monkeypatch.setattr(bridge_identity, "require_account_profile", lambda _: "profile")
        monkeypatch.setattr(bridge_client, 'refresh_manifest_async', lambda **_: None)
        values = {"manifest": {"servers": []}, "manifest_error": None, "manifest_fetching": False,
                  "manifest_restored": False, **client_state}
        for name, value in values.items():
            monkeypatch.setattr(bridge_client_state, name, value)
        monkeypatch.setattr(desktop_cloud_skills, "status", lambda: group)
        monkeypatch.setattr(desktop_cloud_bundles, "status", lambda: {"agent": other, "plugin": other})
        return bridge_status.initial_sync_status()

    return arrange


@pytest.mark.parametrize("arguments, ready, pending", [
    ({"rows": [_row()]}, True, 0),
    ({"rows": [_row()], "manifest_fetching": True}, False, 0),
    ({"rows": [_row()], "other": {"revision": ""}}, False, 0),
    ({"rows": [_row(revision="old")]}, False, 1),
    ({"rows": [_row()], "error": "download failed"}, False, 0),
], ids=["complete", "downloading", "missing_manifest", "old_revision", "error"])
def test_model_manifest_does_not_mark_partial_capabilities_ready(sync, arguments, ready, pending):
    status = sync(**arguments)
    assert status["ready"] is ready and status["pending"] == pending


def test_logout_cannot_report_cached_manifest_as_ready(monkeypatch):
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: None)
    monkeypatch.setattr(bridge_client_state, 'manifest', {"servers": []})
    assert bridge_status.initial_sync_status()["ready"] is False


@pytest.mark.parametrize("state, fetching, cloud_error, ready", [
    ("ready", True, None, True),        # restart: background re-check does not block
    ("ready", False, "offline", True),  # restart while offline: cached view stays usable
    ("pending", True, None, False),     # cloud added work since last start: wait for it
])
def test_restored_manifests_are_ready_while_cloud_rechecks(sync, state, fetching, cloud_error, ready):
    status = sync([_row(state)], manifest_restored=True, manifest_error=cloud_error, manifest_fetching=fetching)
    assert status["ready"] is ready
    if ready:
        assert status["error"] is None and status["can_continue"] is False
