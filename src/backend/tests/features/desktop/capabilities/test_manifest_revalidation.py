"""Cloud side of the background capability check: cached revisions answer 304s cheaply."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.capabilities.manifest_protocol import build_skill_manifest, skill_content_hash
from features.desktop.api import capability_dependencies, capability_manifests
from features.desktop.capability import manifest_cache, service
from features.desktop.capability import skills as cloud_skills

USER = "u-1"
PATHS = {
    "mcp": ("/v1/desktop/capability/manifest", "build_user_capability_manifest"),
    "skill": ("/v1/desktop/capability/skills/manifest", "build_user_skill_manifest"),
    "agent": ("/v1/desktop/capability/agents/manifest", "build_user_agent_manifest"),
    "plugin": ("/v1/desktop/capability/plugins/manifest", "build_user_plugin_manifest"),
}


@pytest.fixture
def stamp(monkeypatch):
    value = {"revision": "cap-1"}
    monkeypatch.setattr(manifest_cache, "capability_stamp", lambda: value["revision"])
    manifest_cache.clear()
    yield value
    manifest_cache.clear()


@pytest.fixture
def client(stamp, monkeypatch):
    monkeypatch.setattr(capability_dependencies, "public_content", lambda _uid, value, **_k: value())
    app = FastAPI()
    app.include_router(capability_manifests.router)
    app.dependency_overrides[capability_dependencies.require_capability_user] = lambda: USER
    return TestClient(app)


def _manifest(name="a"):
    return build_skill_manifest([{"skill_id": name, "content_hash": "0" * 64, "enabled": True}])


def _builder_must_not_run(*_a, **_k):
    raise AssertionError("a matching revalidation must not rebuild the manifest")


@pytest.mark.parametrize("kind", sorted(PATHS))
def test_matching_revalidation_is_answered_from_the_cached_revision(client, monkeypatch, kind):
    path, builder = PATHS[kind]
    manifest = _manifest()
    manifest_cache.put(kind, USER, manifest, stamp="cap-1", built_at=time.monotonic())
    monkeypatch.setattr(service, builder, _builder_must_not_run)
    response = client.get(path, headers={"If-None-Match": f'"{manifest["revision"]}"'})
    assert response.status_code == 304
    assert response.headers["etag"] == f'"{manifest["revision"]}"'


def test_no_cache_and_mismatched_revisions_take_the_full_path(client, monkeypatch, stamp):
    path, builder = PATHS["skill"]
    cached, fresh = _manifest("a"), _manifest("b")
    manifest_cache.put("skill", USER, cached, stamp="cap-1", built_at=time.monotonic())
    calls = []

    def build(user_id, *, use_cache=True):
        calls.append(use_cache)
        return fresh

    monkeypatch.setattr(service, builder, build)
    etag = {"If-None-Match": f'"{cached["revision"]}"'}
    # Older clients still force a rebuild; a real change is served in full.
    response = client.get(path, headers={**etag, "Cache-Control": "no-cache"})
    assert response.status_code == 200 and response.json()["data"] == fresh
    assert calls == [False]
    # Another worker's admin skill/MCP write moves the shared revision.
    stamp["revision"] = "cap-2"
    assert manifest_cache.revision("skill", USER) is None
    assert client.get(path, headers=etag).status_code == 200
    assert calls == [False, True]
    # Without any validator nothing is short-circuited either.
    assert client.get(path).status_code == 200


def test_cached_revision_expires_with_the_shared_ttl(stamp, monkeypatch):

    manifest_cache.put("agent", USER, _manifest(), stamp="cap-1", built_at=time.monotonic() - 31)
    assert manifest_cache.revision("agent", USER) is None
    assert manifest_cache.get("agent", USER) is None


def _fs_info(skill_dir: Path):
    return SimpleNamespace(is_database=False, content=None, file_path=skill_dir / "SKILL.md")


def test_skill_content_hash_is_reused_until_a_file_changes(tmp_path, monkeypatch):
    skill_dir = tmp_path / "demo"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("one")
    (skill_dir / "a.py").write_text("x")
    reads = []

    def snapshot(sid, info=None):
        reads.append(sid)
        return (skill_dir / "SKILL.md").read_text(), {"a.py": (skill_dir / "a.py").read_text()}, skill_dir

    monkeypatch.setattr(cloud_skills, "_skill_snapshot", snapshot)
    cloud_skills._content_hash_memo.clear()
    info = _fs_info(skill_dir)
    first = cloud_skills._content_hash("demo", info, "cap-1")
    assert first == skill_content_hash("one", {"a.py": "x"})
    assert cloud_skills._content_hash("demo", info, "cap-2") == first
    assert reads == ["demo"], "unchanged files are not re-read or re-hashed"

    (skill_dir / "a.py").write_text("changed")
    st = (skill_dir / "a.py").stat()
    os.utime(skill_dir / "a.py", ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert cloud_skills._content_hash("demo", info, "cap-2") == skill_content_hash("one", {"a.py": "changed"})
    (skill_dir / "b.md").write_text("new")
    cloud_skills._content_hash("demo", info, "cap-2")
    assert reads == ["demo", "demo", "demo"]


def test_db_skill_hash_follows_the_capability_revision(monkeypatch):
    body = {"md": "v1"}
    reads = []

    def snapshot(sid, info=None):
        reads.append(sid)
        return body["md"], {}, None

    monkeypatch.setattr(cloud_skills, "_skill_snapshot", snapshot)
    cloud_skills._content_hash_memo.clear()
    info = SimpleNamespace(is_database=True, content=None, file_path=Path("/db/sk/SKILL.md"))
    assert cloud_skills._content_hash("sk", info, "cap-1") == skill_content_hash("v1", {})
    assert cloud_skills._content_hash("sk", info, "cap-1") == skill_content_hash("v1", {})
    body["md"] = "v2"  # an admin_skills write bumps the shared revision
    assert cloud_skills._content_hash("sk", info, "cap-2") == skill_content_hash("v2", {})
    assert cloud_skills._content_hash("sk", info, None) == skill_content_hash("v2", {})
    assert reads == ["sk", "sk", "sk"]


def test_bundle_download_authorizes_against_the_cached_manifest(monkeypatch, tmp_path):
    calls = []

    def build(user_id, *, use_cache=True):
        calls.append(use_cache)
        return {"skills": [{"skill_id": "demo"}]}

    monkeypatch.setattr(cloud_skills, "build_user_skill_manifest", build)
    monkeypatch.setattr(cloud_skills, "_skill_snapshot", lambda sid, info=None: ("md", {}, None))
    data, digest = cloud_skills.resolve_skill_bundle(USER, "demo")
    assert data and digest == skill_content_hash("md", {})
    assert cloud_skills.resolve_skill_bundle(USER, "other") is None
    assert calls == [True, True]
