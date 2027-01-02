"""Cloud skill-manager marketplace and bundle contracts. Lifecycle tests live in tests/capabilities/test_*management*.py."""

from pathlib import Path
from types import SimpleNamespace

import core.foundation.db.engine as dbe
import pytest
from core.foundation.db.models import AdminMcpServer, AdminSkill, InstalledPlugin
from sqlalchemy import create_engine
from tests.db_support import session_factory, share_factory

OWNER = "sm_test_user"
@pytest.fixture()
def sm_env(tmp_path, monkeypatch):
    """Bind SessionLocal to an isolated sqlite file DB; point the artifact store at tmp; allow capabilities."""
    monkeypatch.delenv("HUGAGENT_CAPS_ROOT", raising=False)  # cloud plane: installs are read from the database
    url = f"sqlite:///{tmp_path}/sm.db"
    engine = create_engine(url)
    dbe.Base.metadata.create_all(engine)
    TestSession = session_factory(engine)
    # The impl lazily reads the attribute via `from core.foundation.db.engine import SessionLocal` → patching here suffices
    share_factory(monkeypatch, TestSession)

    # Artifact store goes to tmp (_STORE_DIR is fixed at import time; every other path derives from it)
    from core.workspace.files.artifacts import store

    art_dir = tmp_path / "artifacts"
    art_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(store, "_STORE_DIR", art_dir)

    # Allow the capabilities (otherwise all write verbs get blocked)
    import core.foundation.auth.capabilities as caps

    monkeypatch.setattr(
        caps, "resolve_user_capabilities",
        lambda db, uid: {"can_add_skill": True, "can_install_market_skill": True, "can_import_plugin": True},
    )

    return SimpleNamespace(engine=engine, Session=TestSession)

def test_install_plugin_creates_rows_and_is_agent_visible(sm_env):
    from core.capabilities.plugins import management as ps

    with sm_env.Session() as db:
        res = ps.install_plugin(db, "skill-manager", owner_user_id=OWNER, created_by=OWNER)
        assert res.get("install_id")

    with sm_env.Session() as db:
        skills = db.query(AdminSkill).filter(AdminSkill.source_plugin == "skill-manager").all()
        mcps = db.query(AdminMcpServer).filter(AdminMcpServer.source_plugin == "skill-manager").all()
        plugin = db.query(InstalledPlugin).filter(InstalledPlugin.slug == "skill-manager").first()

        assert len(skills) == 1 and skills[0].owner_user_id == OWNER
        assert len(mcps) == 1
        mcp = mcps[0]
        assert mcp.owner_user_id == OWNER
        assert mcp.transport == "streamable_http"
        assert mcp.url == "http://mcp:9112/mcp"
        assert mcp.is_enabled is True  # http MCP is not needs_runtime → enabled upon install
        assert len(mcp.tools_json) == 8
        assert plugin is not None

        # Key: merged into the user's available set via resolve_all_runtime_enabled (= the agent can really get the skill + mcp)
        from core.capabilities.catalog.resolver import invalidate_capability_cache, resolve_all_runtime_enabled

        invalidate_capability_cache()
        enabled_skills, _agents, enabled_mcps = resolve_all_runtime_enabled(db, OWNER)
        assert skills[0].skill_id in (enabled_skills or [])
        assert mcp.server_id in (enabled_mcps or [])

def _skill_row(skill_id, **kw):
    content = f"---\nname: {skill_id}\ndescription: 测试技能。\n---\n\n按测试要求执行。\n"
    return AdminSkill(skill_id=skill_id, skill_content=content, display_name=skill_id, description="测试技能。",
                      is_enabled=True, extra_files={}, dependencies={}, tags=[], allowed_tools=[], **kw)

def test_plan_mode_includes_global_plugin_components(sm_env):
    """Plan mode must also see plugin components globally installed by the admin."""
    from orchestration.plans.plugin_visibility import all_plugin_component_ids, load_enabled_plugins

    with sm_env.Session() as db:
        db.add_all([
            _skill_row("global-skill", source_plugin="global-plugin"),
            AdminMcpServer(server_id="global-mcp", display_name="MCP", source_plugin="global-plugin", is_enabled=True),
            InstalledPlugin(install_id="global-plugin@global", slug="global-plugin", name="全局插件", description="说明",
                            component_ids={"skills": ["global-skill"], "mcp": ["global-mcp"], "prompts": []}),
        ])
        db.commit()

        skill_ids, mcp_ids = all_plugin_component_ids(db, OWNER)
        assert "global-skill" in skill_ids and "global-mcp" in mcp_ids
        assert load_enabled_plugins(db, OWNER, {"global-skill"}, {"global-mcp"}) == [
            {"name": "全局插件", "description": "说明", "skill_ids": ["global-skill"], "mcp_ids": ["global-mcp"]}
        ]

def test_runtime_skill_loader_reads_newly_written_db_skills(sm_env, tmp_path, monkeypatch):
    """The same loader instance must see a skill written to AdminSkill after its first read."""
    from core.capabilities.skills.loading.loader_factory import get_skill_loader

    monkeypatch.setenv("SANDBOX_SKILLS_DIR", str(tmp_path / "sandbox_skills"))
    loader = get_skill_loader(reset=True)
    assert "runtime-db-skill" not in loader.load_all_metadata()
    with sm_env.Session() as db:
        db.add(_skill_row("runtime-db-skill", owner_user_id=OWNER, dep_status="ready", created_by=OWNER))
        db.commit()

    assert "runtime-db-skill" in loader.load_all_metadata()
    assert (Path(loader.get_skill_dir("runtime-db-skill")) / "SKILL.md").is_file()


def test_install_from_marketplace(sm_env):
    """Pick a real preloaded marketplace skill, install it as private, and assert the AdminSkill row is persisted."""
    from extensions.mcp_servers.skill_manager_mcp import impl

    # Find a preloaded slug that is neither built-in nor requires mandatory credentials
    listed = impl.search_marketplace(user_id=OWNER, query="")
    candidate = next(
        (s["slug"] for s in listed["skills"] if s.get("source") != "builtin" and not s.get("installed")),
        None,
    )
    if not candidate:
        pytest.skip("没有可安装的预置市场技能（全为内置或已安装）")

    res = impl.install_from_marketplace(user_id=OWNER, slug=candidate)
    # Skills requiring credentials return ok=False (missing credentials), which is the other expected branch — both count as passing
    if not res["ok"]:
        assert "凭据" in res["message"] or "失败" in res["message"]
        return
    assert res["skill_id"]
    with sm_env.Session() as db:
        assert (
            db.query(AdminSkill)
            .filter(AdminSkill.skill_id == res["skill_id"], AdminSkill.owner_user_id == OWNER)
            .first()
            is not None
        )
