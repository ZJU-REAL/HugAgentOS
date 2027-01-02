"""Hugo's skills and plugins are synced as files into /workspace/skills and /workspace/plugins on events."""
import json
import os
import shutil

import pytest

from tests.test_personal_agent import sessions, personal_agent_on  # noqa: F401
from personal_agent.context import AgentContext
from personal_agent.models import PersonalAgent
from personal_agent.capability_sync import background, plan, runner, tree
from personal_agent.skills import builtin_skills

BUILTINS = [skill["id"] for skill in builtin_skills()]


@pytest.fixture
def volume(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_AGENT_VOLUME_ROOT", str(tmp_path / "volume"))
    monkeypatch.delenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", raising=False)
    return tmp_path / "volume"


@pytest.fixture
def catalog(monkeypatch, tmp_path):
    """Two catalog skills and one plugin, with their directories on disk like the skill loader's."""
    root = tmp_path / "catalog"
    def skill(ident, body):
        (root / ident / "scripts").mkdir(parents=True, exist_ok=True)
        (root / ident / "SKILL.md").write_text("---\nname: " + ident + "\ndescription: d\n---\n" + body)
        (root / ident / "scripts" / "run.sh").write_text("echo hi\n")
        os.chmod(root / ident / "scripts" / "run.sh", 0o755)
    for ident in ("custom-skill", "other-skill", "plugin-skill"):
        skill(ident, ident + " v1")
    state = {"skills": ["custom-skill", "other-skill", "plugin-skill"], "mcps": ["plugin-tool"],
             "plugins": [{"install_id": "sample@owner", "slug": "sample", "name": "Sample", "enabled": True,
                          "skills": ["plugin-skill"], "mcp": ["plugin-tool"]}], "root": root, "skill": skill}

    class Loader:
        def get_skill_dir(self, ident):
            path = root / ident
            return str(path) if path.is_dir() else None
    monkeypatch.setattr("core.capabilities.skills.loading.loader_factory.get_skill_loader", lambda reset=False: Loader())
    monkeypatch.setattr("core.capabilities.catalog.resolver.resolve_all_runtime_enabled",
                        lambda db, uid: (state["skills"], [], state["mcps"]))
    monkeypatch.setattr("core.capabilities.plugins.management.list_installed", lambda db, **kw: state["plugins"])
    monkeypatch.setattr("features.desktop.capabilities.device_catalog.plugin_entries", lambda user_id=None: [])
    return state


def workspace(volume, db):
    agent = db.query(PersonalAgent).filter(PersonalAgent.user_id == "owner").one()
    return volume / agent.id / "workspace"


def bind(sessions, volume, **config):
    """Save the owner's bindings: the workspace they were synced into and the sync's status."""
    with sessions() as db:
        view = AgentContext(db, "owner").identity.configure(config)
        return workspace(volume, db), view["config"]["capability_sync"]


def manifest(ws, kind):
    return json.loads((ws / kind / ".synced.json").read_text())


def test_binding_save_syncs_builtin_selected_and_plugin(sessions, volume, catalog):
    ws, status = bind(sessions, volume, skill_ids=["custom-skill"], mcp_ids=[], plugin_ids=["sample@owner"])
    assert status["status"] == "ok" and status["error"] is None and status["skipped"] == []
    skills = manifest(ws, "skills")
    assert skills["version"] == 1 and set(skills["skills"]) == {"custom-skill", *BUILTINS}
    assert {entry["source"] for ident, entry in skills["skills"].items() if ident != "custom-skill"} == {"builtin"}
    custom = skills["skills"]["custom-skill"]
    assert custom["source"] == "selected" and custom["hash"] == tree.digest(tree.read_dir(catalog["root"] / "custom-skill"))
    assert (ws / "skills/custom-skill/SKILL.md").read_text().endswith("custom-skill v1")
    assert os.stat(ws / "skills/custom-skill/scripts/run.sh").st_mode & 0o111
    # Plugin skills live only under the plugin.
    assert not (ws / "skills/plugin-skill").exists() and (ws / "plugins/sample/skills/plugin-skill/SKILL.md").is_file()
    entry = manifest(ws, "plugins")["plugins"]["sample"]
    assert entry == {**entry, "install_id": "sample@owner", "name": "Sample", "mcp_ids": ["plugin-tool"],
                     "skills": {"plugin-skill": "skills/plugin-skill"}, "hash": tree.digest(tree.read_dir(ws / "plugins/sample"))}
    assert json.loads((ws / "plugins/sample/plugin.json").read_text())["name"] == "sample"


def test_unbinding_removes_only_platform_copies(sessions, volume, catalog):
    ws, _ = bind(sessions, volume, skill_ids=["custom-skill"], mcp_ids=[], plugin_ids=["sample@owner"])
    (ws / "skills" / "ctrip-hotel-price").mkdir()
    (ws / "skills" / "ctrip-hotel-price" / "SKILL.md").write_text("mine")
    _, status = bind(sessions, volume, skill_ids=["other-skill"], plugin_ids=[])
    assert status["status"] == "ok"
    assert not (ws / "skills" / "custom-skill").exists()
    assert (ws / "skills" / "other-skill" / "SKILL.md").is_file()
    assert (ws / "skills" / "ctrip-hotel-price" / "SKILL.md").read_text() == "mine"
    assert set(manifest(ws, "skills")["skills"]) == {"other-skill", *BUILTINS}
    assert not (ws / "plugins" / "sample").exists() and manifest(ws, "plugins")["plugins"] == {}


def test_hugo_own_dir_with_platform_id_wins_and_is_reported(sessions, volume, catalog):
    with sessions() as db:
        svc = AgentContext(db, "owner")
        svc.identity.ensure()
        ws = workspace(volume, db)
        (ws / "skills" / "custom-skill").mkdir(parents=True)
        (ws / "skills" / "custom-skill" / "SKILL.md").write_text("Hugo wrote this")
        view = svc.identity.configure({"skill_ids": ["custom-skill"]})
    status = view["config"]["capability_sync"]
    assert status["skipped"] == [{"id": "custom-skill", "reason": "name_taken"}]
    assert (ws / "skills" / "custom-skill" / "SKILL.md").read_text() == "Hugo wrote this"
    assert "custom-skill" not in manifest(ws, "skills")["skills"]


def test_upgrade_replaces_changed_and_keeps_unchanged(sessions, volume, catalog):
    ws, _ = bind(sessions, volume, skill_ids=["custom-skill", "other-skill"])
    with sessions() as db:
        before = os.stat(ws / "skills" / "other-skill").st_ino
        catalog["skill"]("custom-skill", "custom-skill v2")
        assert runner.sync(db, "owner")["status"] == "ok"
    assert (ws / "skills" / "custom-skill" / "SKILL.md").read_text().endswith("v2")
    assert os.stat(ws / "skills" / "other-skill").st_ino == before


def test_revoked_skill_is_removed_on_event_sync(sessions, volume, catalog):
    ws, _ = bind(sessions, volume, skill_ids=["custom-skill"], plugin_ids=["sample@owner"])
    with sessions() as db:
        catalog["skills"].remove("custom-skill")
        catalog["plugins"][0]["enabled"] = False
        runner.sync(db, "owner")
    assert not (ws / "skills" / "custom-skill").exists()
    assert not (ws / "plugins" / "sample").exists()


def test_catalog_outage_keeps_copies_and_reports_failure(sessions, volume, catalog):
    ws, _ = bind(sessions, volume, skill_ids=["custom-skill"])
    with sessions() as db:
        catalog["skills"] = None
        status = runner.sync(db, "owner")
    assert status["status"] == "failed" and status["error"]
    assert (ws / "skills" / "custom-skill" / "SKILL.md").is_file()


def test_links_in_workspace_are_never_followed(sessions, volume, catalog, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    with sessions() as db:
        AgentContext(db, "owner").identity.configure({"skill_ids": ["custom-skill"]})
        ws = workspace(volume, db)
        # The agent swaps a synced copy for a link out of the workspace.
        shutil.rmtree(ws / "skills" / "custom-skill")
        os.symlink(outside, ws / "skills" / "custom-skill")
        assert runner.sync(db, "owner")["status"] == "ok"
        assert (ws / "skills" / "custom-skill").is_dir() and not (ws / "skills" / "custom-skill").is_symlink()
        AgentContext(db, "owner").identity.configure({"skill_ids": []})
    assert (outside / "keep.txt").read_text() == "keep"
    # A /workspace/skills that is itself a link is refused.
    with sessions() as db:
        ws = workspace(volume, db)
    shutil.rmtree(ws / "skills")
    os.symlink(outside, ws / "skills")
    with sessions() as db:
        assert runner.sync(db, "owner")["status"] == "failed"
    assert sorted(p.name for p in outside.iterdir()) == ["keep.txt"]


def test_tampered_manifest_cannot_delete_outside(volume, tmp_path):
    ws = volume / "pa_x" / "workspace"
    (ws / "skills").mkdir(parents=True)
    (volume / "pa_x" / "precious").write_text("x")
    (ws / "skills" / ".synced.json").write_text(json.dumps(
        {"version": 1, "skills": {"../precious": {"source": "selected", "hash": "h"}, "..": {"source": "selected"}}}))
    status = runner.apply("pa_x", plan.Plan(skills={}, plugins={}))
    assert status["status"] == "ok"
    assert (volume / "pa_x" / "precious").exists()


def test_background_queue_admin_event_and_builtin_check(sessions, volume, catalog, monkeypatch):
    queue = background.Queue(debounce=0)
    monkeypatch.setattr(background, "queue", queue)
    monkeypatch.setattr("personal_agent.capability_sync.queue", queue)
    monkeypatch.setattr(background, "_checked", set())
    with sessions() as db:
        AgentContext(db, "owner").identity.configure({"skill_ids": ["custom-skill"]})
        ws = workspace(volume, db)
        # New agents default to the enabled plugins; "other" starts with none.
        plugins, catalog["plugins"] = catalog["plugins"], []
        AgentContext(db, "other").identity.ensure()
        catalog["plugins"] = plugins
    from personal_agent import capability_sync
    assert capability_sync.request_all() is False  # not started: nothing runs in the background
    queue.start()
    # An admin upgrade: the core skill refresh stage reaches the registered listener.
    from core.foundation.harness.registry.cache_invalidation import cache_invalidators
    monkeypatch.setattr(cache_invalidators(), "callbacks", {})
    from core.foundation.harness.registry import extension_points
    monkeypatch.setattr(extension_points.registration_state(), "lifecycle", [])
    capability_sync.install()
    catalog["skill"]("custom-skill", "custom-skill v3")
    cache_invalidators().run("after_skill_refresh")
    assert queue.idle()
    assert (ws / "skills" / "custom-skill" / "SKILL.md").read_text().endswith("v3")
    # "other" never bound anything: the admin sweep leaves it alone; the built-in check syncs it once.
    with sessions() as db:
        other = db.query(PersonalAgent).filter(PersonalAgent.user_id == "other").one()
        assert "capability_sync" not in (other.config or {})
        assert background.check_builtins(other.id, "other") is True
        assert queue.idle()
        assert background.check_builtins(other.id, "other") is False  # once per process
        db.expire_all()
        other = db.get(PersonalAgent, other.id)
        assert other.config["capability_sync"]["status"] == "ok"
    synced = manifest(volume / other.id / "workspace", "skills")["skills"]
    assert {k: v["hash"] for k, v in synced.items()} == plan.builtin_hashes()
    # A deploy that changed a built-in: the next process sees a different hash and resyncs.
    monkeypatch.setattr(background, "_checked", set())
    monkeypatch.setattr(plan, "builtin_hashes", lambda: {"pa-new": "h"})
    assert background.check_builtins(other.id, "other") is True
    assert queue.idle()
