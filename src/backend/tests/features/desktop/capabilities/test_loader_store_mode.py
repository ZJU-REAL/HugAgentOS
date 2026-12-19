"""The real skill loader with the desktop store enabled: resolver-driven merge, no priority override."""

from __future__ import annotations

import time

import pytest
from core.capabilities.constants import KIND_SKILL
from core.capabilities.manifest_protocol import skill_content_hash
from core.capabilities.reference import cloud_ref, profile_id
from core.capabilities.skills import config as skill_config
from core.capabilities.skills.loader import MultiSourceSkillLoader
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import registry, skill_account, skill_paths, skills, store
from features.desktop.capabilities.paths import revision_for_hash
from tests.features.desktop.capabilities._cloud_identity import CLOUD_BASE, cloud_token, skill_md

STATE = {"cloud_base": CLOUD_BASE, "token": cloud_token("u-1", center="center-u-1", session="session-u-1"), "expires_at": 0}
PROFILE = profile_id(STATE["cloud_base"], "u-1")


@pytest.fixture
def env(tmp_path, monkeypatch, index_db, caps_root):
    monkeypatch.setenv("SANDBOX_SKILLS_DIR", str(tmp_path / "ws" / "skills"))
    monkeypatch.setenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", "s")
    builtin = tmp_path / "builtin"
    (builtin / "ppt-design").mkdir(parents=True)
    (builtin / "ppt-design" / "SKILL.md").write_text(skill_md("ppt-design", "shipped\n"))
    monkeypatch.setattr(skill_config, "_builtin_skills_dir", lambda: builtin)
    monkeypatch.setattr(skill_paths, "builtin_dir", lambda: builtin)
    real_sources = skill_config.get_default_skill_sources

    def _sources():
        return [
            skill_config.SkillSourceConfig("built-in", builtin, s.priority, True) if s.name == "built-in" else s
            for s in real_sources()
            if s.name != "admin"
        ]

    monkeypatch.setattr(skill_config, "get_default_skill_sources", _sources)
    monkeypatch.setattr("core.capabilities.skills.loader.get_enabled_skill_sources", lambda: [s for s in _sources() if s.enabled])
    bridge_identity.reset_for_tests()
    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: True)
    monkeypatch.setattr(bridge_identity, "get_state", lambda: dict(STATE, expires_at=time.time() + 60))
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "u-1")
    yield builtin
    bridge_identity.reset_for_tests()


def _install_cloud(sid: str, body: str) -> str:
    md = skill_md(sid, body + "\n")
    h = skill_content_hash(md, {})
    rev = revision_for_hash(h)
    inst = registry.upsert(profile_id=PROFILE, ref=cloud_ref(STATE["cloud_base"], KIND_SKILL, sid, scope="shared"), content_hash=h)
    store.write_from_files(KIND_SKILL, PROFILE, sid, rev, {"SKILL.md": md})
    registry.set_state(inst.install_id, "ready", resolved_revision=rev)
    return inst.install_id


def test_loader_builds_with_store_and_resolves_same_id(env):
    meta = MultiSourceSkillLoader().load_all_metadata()
    assert set(meta) == {"ppt-design"} and meta["ppt-design"].skill_path.startswith("built-in:")
    _install_cloud("ppt-design", "from cloud")
    _install_cloud("market-x", "cloud only")
    loader = MultiSourceSkillLoader()
    meta = loader.load_all_metadata()
    assert set(meta) == {"ppt-design", "market-x"} and meta["ppt-design"].skill_path.startswith("cloud:")
    res = skills.last_resolution("__loader__")
    assert res.reasons["ppt-design"] == "account_unique" and not res.conflicts
    assert "from cloud" in loader.load_skill_full("ppt-design").instructions and loader.get_skill_source("market-x") == "cloud"
    registry.set_preference(KIND_SKILL, "ppt-design", "skill:builtin:ppt-design", chosen_by="u-1")
    assert MultiSourceSkillLoader().load_all_metadata()["ppt-design"].skill_path.startswith("built-in:")
    assert skills.last_resolution("__loader__").reasons["ppt-design"] == "preference"
