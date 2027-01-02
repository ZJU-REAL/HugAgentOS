"""Startup keeps the skill view it finds; only links that point elsewhere move."""

from __future__ import annotations

import os

import pytest

from core.capabilities.skills.local_folders import sync_builtin_skills_to_sandbox_dir
from core.foundation.infra.host_os import directory_links
from features.desktop.capabilities import registry, skill_paths, skill_views
from features.desktop.local.skills import service as skill_service
from tests.db_support import share_factory


def _skill(root, name):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\nBody\n")
    return folder


@pytest.fixture
def view(tmp_path, monkeypatch, caps_root, index_db):
    from core.foundation.db.engine import Base
    from core.foundation.harness.registry.run_capabilities import has_run_capabilities

    Base.metadata.create_all(index_db.kw["bind"])
    share_factory(monkeypatch, index_db)
    monkeypatch.setenv("SANDBOX_SKILLS_DIR", str(tmp_path / "workspace" / "skills"))
    release = tmp_path / "release-a"
    _skill(release, "alpha")
    monkeypatch.setattr(skill_paths, "builtin_dir", lambda: release)
    assert has_run_capabilities()
    sync_builtin_skills_to_sandbox_dir()
    return tmp_path / "workspace" / "skills"


def test_restart_does_not_replace_current_links(view):
    before = os.lstat(view / "alpha")
    assert sync_builtin_skills_to_sandbox_dir() == 0
    after = os.lstat(view / "alpha")
    assert (before.st_ino, before.st_ctime_ns) == (after.st_ino, after.st_ctime_ns)


def test_upgrade_repoints_links_into_the_removed_release(view, tmp_path, monkeypatch):
    import shutil

    upgraded = tmp_path / "release-b"
    target = _skill(upgraded, "alpha")
    monkeypatch.setattr(skill_paths, "builtin_dir", lambda: upgraded)
    shutil.rmtree(tmp_path / "release-a")
    sync_builtin_skills_to_sandbox_dir()
    assert directory_links.read_directory_link(view / "alpha").resolve() == target.resolve()


def test_restart_never_reinstalls_an_uninstalled_loose_folder(view, caps_root):
    loose = _skill(caps_root / "skills", "dropped")
    installed = skill_service.install("local-u1", str(loose))
    skill_service.uninstall("local-u1", installed["install_id"], installed["revision"])
    sync_builtin_skills_to_sandbox_dir()
    assert registry.get(installed["install_id"]).state == "removed"
    assert not registry.list_installations(kind="skill", profile_id="local")
    assert (loose / "SKILL.md").is_file()
    assert skill_views.rebuild_device_view().blocked == {}
