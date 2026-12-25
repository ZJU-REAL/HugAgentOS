"""Cold downloads overlap without losing results or refreshing each package view."""
import threading
from contextlib import nullcontext

from features.desktop.bridge import identity as bridge_identity
from features.desktop.bridge import skills as cloud_skills
from features.desktop.capabilities import manifest_order, skill_views, skills


def test_prepare_overlaps_four_downloads_and_preserves_failures(monkeypatch):
    barrier = threading.Barrier(4, timeout=5)
    refreshed = []

    def prepare_one(state, iid):
        # Two complete waves: a serial implementation cannot pass this barrier.
        barrier.wait()
        assert state == {"account": "same-account"}
        if iid == "3":
            raise ValueError("bad package")
        return {"id": iid}

    monkeypatch.setattr(cloud_skills, "prepare_one", prepare_one)
    monkeypatch.setattr(skills, "bump_view_generation", lambda: None)
    monkeypatch.setattr(skill_views, 'rebuild_views', lambda owner: refreshed.append(owner))
    monkeypatch.setattr('core.capabilities.skills.cache_refresh.refresh_skill_caches', lambda: None)
    result = cloud_skills.prepare({"account": "same-account"}, [str(i) for i in range(8)])
    assert [row["install_id"] for row in result] == [str(i) for i in range(8)]
    assert [row["install_id"] for row in result if not row["ok"]] == ["3"]
    assert refreshed == [None]


def test_failed_batch_still_refreshes_manifest_revocations(monkeypatch):
    refreshed = []
    monkeypatch.setattr(cloud_skills, "capabilities_enabled", lambda: True)
    monkeypatch.setattr(cloud_skills, "_manifest", None)
    monkeypatch.setattr(cloud_skills, "_fetch_manifest", lambda _: {"revision": "new", "skills": [{}]})
    monkeypatch.setattr(bridge_identity, "require_account_profile", lambda _: "profile")
    monkeypatch.setattr(bridge_identity, "account_scope", lambda _: nullcontext())
    monkeypatch.setattr(manifest_order, "apply", lambda *_: nullcontext())
    monkeypatch.setattr(cloud_skills, "_reconcile_intent", lambda *_: ["id"])
    monkeypatch.setattr(cloud_skills, "prepare", lambda *_: [{"ok": False}])
    monkeypatch.setattr(skills, "bump_view_generation", lambda: None)
    monkeypatch.setattr(skill_views, "rebuild_views", lambda *_: refreshed.append(True))
    monkeypatch.setattr("core.capabilities.skills.cache_refresh.refresh_skill_caches", lambda: None)
    cloud_skills.sync_blocking({})
    assert refreshed == [True]
