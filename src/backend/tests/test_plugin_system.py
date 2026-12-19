"""Plugin system tests: import Claude Code / Codex / native plugin packages → persist to DB → uninstall."""

import io
import json
import zipfile

import pytest

from core.capabilities.plugins import management as ps
from core.capabilities.plugins.management import components as plugin_components
from core.capabilities.plugins.packaging import importer as pi
from core.db.models import AdminMcpServer, AdminSkill, InstalledPlugin, UserShadow
from features.marketplace import plugin_market
from tests.plugin_test_support import _make_cc_plugin, _zip_cc_plugin

OWNER = "test_user_123"


def _import_cc(db_session, tmp_path, *, owner=OWNER, token="x"):
    return ps.import_plugin(db_session, _make_cc_plugin(tmp_path), owner_user_id=owner, secrets={"api_token": token})


def _plugin_skills(db_session, slug="hello-toolkit"):
    return db_session.query(AdminSkill).filter(AdminSkill.source_plugin == slug)


def _plugin_mcps(db_session, slug="hello-toolkit", transport=None):
    q = db_session.query(AdminMcpServer).filter(AdminMcpServer.source_plugin == slug)
    return q.filter(AdminMcpServer.transport == transport) if transport else q


def test_normalize_cc_plugin(tmp_path):
    np = pi.normalize_plugin_dir(_make_cc_plugin(tmp_path))
    assert (np.kind, np.slug, np.version) == ("claude", "hello-toolkit", "2.1.0")
    assert sorted(s.name for s in np.skills) == ["farewell", "hello-greeter"]
    greeter = next(s for s in np.skills if s.name == "hello-greeter")
    assert "references/style.md" in greeter.extra_files and "scripts/greet.py" in greeter.extra_files
    mcp = {m.name: m for m in np.mcp}
    assert mcp["weather-remote"].transport == "streamable_http" and mcp["weather-remote"].needs_runtime is False
    assert mcp["local-fs"].transport == "stdio" and mcp["local-fs"].needs_runtime is True
    assert not any("${CLAUDE_PLUGIN_ROOT}" in a for a in mcp["local-fs"].args)
    assert "api_token" in [s["key"] for s in np.required_secrets]
    assert {"hooks", "command", "subagent"} <= {d["type"] for d in np.dropped}


def test_import_cc_plugin_into_db(tmp_path, db_session):
    result = _import_cc(db_session, tmp_path, token="sk-test-123")
    assert result["kind"] == "claude" and (result["source"] if "source" in result else True)
    report = result["import_report"]
    imported_types = [x["type"] for x in report["imported"]]
    assert imported_types.count("skill") == 2 and imported_types.count("mcp") == 1
    assert len(report["adapted"]) == 1 and report["adapted"][0]["name"] == "local-fs" and len(report["dropped"]) >= 3
    skills = _plugin_skills(db_session).all()
    assert len(skills) == 2 and all(s.owner_user_id == OWNER and s.is_enabled is True for s in skills)
    greeter = next(s for s in skills if "hello-greeter" in s.skill_id)
    assert "${CLAUDE_PLUGIN_ROOT}" not in greeter.skill_content and f"/workspace/skills/{greeter.skill_id}" in greeter.skill_content
    assert "${CLAUDE_PLUGIN_ROOT}" not in greeter.extra_files["references/style.md"]
    assert "secrets.json" in greeter.extra_files and "sk-test-123" in greeter.extra_files["secrets.json"]
    remote = _plugin_mcps(db_session, transport="streamable_http").first()
def test_owned_skill_enters_runtime_set(tmp_path, db_session):
    from core.capabilities.catalog.resolver import _owned_enabled_ids
    _import_cc(db_session, tmp_path)
    owned_skills, owned_mcps = _owned_enabled_ids(db_session, OWNER, {})
    assert sum(1 for s in owned_skills if "hello-toolkit" in s) == 2
    assert any("weather-remote" in m for m in owned_mcps) and not any("local-fs" in m for m in owned_mcps)


def test_uninstall_removes_everything(tmp_path, db_session):
    install_id = _import_cc(db_session, tmp_path)["install_id"]
    ps.uninstall_plugin(db_session, install_id, owner_user_id=OWNER)
    assert _plugin_skills(db_session).count() == 0 and _plugin_mcps(db_session).count() == 0
    assert db_session.query(InstalledPlugin).filter(InstalledPlugin.install_id == install_id).count() == 0


def test_installed_detail_lists_components(tmp_path, db_session):
    install_id = _import_cc(db_session, tmp_path)["install_id"]
    detail = ps.get_installed_detail(db_session, install_id, owner_user_id=OWNER)
    assert detail["name"] and len(detail["skills"]) == 2
    greeter = next(s for s in detail["skills"] if "hello-greeter" in s["skill_id"])
    assert greeter["instructions"] and "references/style.md" in greeter["files"] and greeter["has_secrets"] is True
    transports = {m["transport"] for m in detail["mcp"]}
    assert "streamable_http" in transports and "stdio" in transports
    assert next(m for m in detail["mcp"] if m["transport"] == "stdio")["needs_runtime"] is True
    with pytest.raises(Exception):
        ps.get_installed_detail(db_session, install_id, owner_user_id="someone_else")


def test_enable_disable_toggle(tmp_path, db_session):
    install_id = _import_cc(db_session, tmp_path)["install_id"]
    ps.set_plugin_enabled(db_session, install_id, enabled=False, owner_user_id=OWNER)
    assert all(s.is_enabled is False for s in _plugin_skills(db_session).all())
    ps.set_plugin_enabled(db_session, install_id, enabled=True, owner_user_id=OWNER)
    assert all(s.is_enabled is True for s in _plugin_skills(db_session).all())
    assert _plugin_mcps(db_session, transport="stdio").first().is_enabled is False


def test_detect_codex_plugin(tmp_path):
    pdir = tmp_path / "codex-plug"
    (pdir / ".codex-plugin").mkdir(parents=True)
    (pdir / ".codex-plugin" / "plugin.json").write_text(json.dumps({"name": "codex-plug", "version": "1.0.0", "description": "codex demo", "interface": {"composerIcon": "./assets/icon.png"}}), encoding="utf-8")
    sk = pdir / "skills" / "summarize"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text("---\nname: summarize\ndescription: Summarizes long text into bullet points\n---\nSummarize.\n", encoding="utf-8")
    np = pi.normalize_plugin_dir(pdir)
    assert (np.kind, np.icon, [s.name for s in np.skills]) == ("codex", "./assets/icon.png", ["summarize"])


def test_reject_non_plugin_dir(tmp_path):
    (tmp_path / "random.txt").write_text("nope", encoding="utf-8")
    with pytest.raises(Exception):
        pi.normalize_plugin_dir(tmp_path)


def test_builtin_plugin_list_and_install(db_session):
    items = plugin_market.list_plugins(db_session, owner_user_id=OWNER)
    sample = next(it for it in items if it["slug"] == "sample-translator")
    assert sample["installed"] is False and sample["skills_count"] == 1
    assert ps.install_plugin(db_session, "sample-translator", owner_user_id=OWNER)["action"] == "installed"
    sk = _plugin_skills(db_session, "sample-translator").all()
    assert len(sk) == 1 and sk[0].is_enabled is True and any("glossary" in f for f in (sk[0].extra_files or {}))
    assert next(it for it in plugin_market.list_plugins(db_session, owner_user_id=OWNER) if it["slug"] == "sample-translator")["installed"] is True


def test_builtin_plugin_component_ids_covers_static_mcp():
    skill_ids, mcp_ids = ps.builtin_plugin_component_ids()
    assert {"automation_task", "skill_manager"} <= set(mcp_ids)
    assert {"scheduled-tasks", "skill-creator"} <= set(skill_ids)


def test_plugin_component_dedup_hides_static_plugin_mcp(db_session):
    from api.routes.v1.catalog import _plugin_component_ids
    _skill_ids, mcp_ids = _plugin_component_ids(db_session)
    assert {"automation_task", "skill_manager"} <= set(mcp_ids)


def test_builtin_firecrawl_plugin_install(db_session):
    fc = next((it for it in plugin_market.list_plugins(db_session, owner_user_id=OWNER) if it["slug"] == "firecrawl"), None)
    assert fc is not None and fc["installed"] is False and fc["skills_count"] == 10 and not fc.get("required_secrets")
    res = ps.install_plugin(db_session, "firecrawl", owner_user_id=OWNER)
    assert res["action"] == "installed"
    sk = _plugin_skills(db_session, "firecrawl").all()
    assert len(sk) == 10 and all(s.is_enabled for s in sk)
    ids = {s.skill_id for s in sk}
    for expected in ("firecrawl-scrape", "firecrawl-search", "firecrawl-crawl", "firecrawl-cli"):
        assert any(i.startswith(expected) for i in ids), f"缺少技能 {expected}"
    assert _plugin_mcps(db_session, "firecrawl").count() == 0
    cli = next(s for s in sk if s.skill_id.startswith("firecrawl-cli"))
    assert "plugin list (插件)" in cli.skill_content and "firecrawl-build" not in cli.skill_content and "firecrawl-workflows" not in cli.skill_content
    out = ps.uninstall_plugin(db_session, res["install_id"], owner_user_id=OWNER)
    assert out["removed_skills"] == 10 and _plugin_skills(db_session, "firecrawl").count() == 0


def test_firecrawl_admin_config_schema_and_guards(db_session):
    ac = ps.get_plugin_detail("firecrawl").get("admin_config")
    assert ac is not None and ac["mode"] == "any" and {f["key"] for f in ac["fields"]} == {"firecrawl.api_key", "firecrawl.api_url"}
    assert all("value" not in f for f in ac["fields"]) and ac["configured"] is False
    by_key = {f["key"]: f for f in ps.get_plugin_admin_config("firecrawl")["fields"]}
    assert "value" in by_key["firecrawl.api_key"] and by_key["firecrawl.api_key"]["secret"] is True and by_key["firecrawl.api_url"]["secret"] is False
    assert ps.admin_config_configured("firecrawl") is False and ps.admin_config_configured("no-such-plugin") is None
    with pytest.raises(Exception):
        ps.set_plugin_admin_config("firecrawl", {"dingtalk.client_id": "x"})


def test_import_from_zip_global(tmp_path, db_session):
    res = ps.import_plugin_from_zip(db_session, _zip_cc_plugin(tmp_path), owner_user_id=None, secrets={"api_token": "g"})
    assert res["kind"] == "claude"
    assert len(_plugin_skills(db_session).filter(AdminSkill.owner_user_id.is_(None)).all()) == 2
    assert any(p["slug"] == "hello-toolkit" for p in ps.list_installed(db_session, owner_user_id=None))
    assert ps.list_installed(db_session, owner_user_id="someone") == []


def test_import_zip_normalizes_windows_backslash_paths(db_session):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("plugin.json", json.dumps({"name": "windows-path-plugin", "version": "1.0.0", "description": "Windows ZIP path compatibility"}))
        zf.writestr("skills\\windows-path-skill\\SKILL.md", "---\nname: windows-path-skill\ndescription: Imported from a Windows ZIP\n---\n\nRun it.\n")
    result = ps.import_plugin_from_zip(db_session, buf.getvalue(), owner_user_id=None)
    assert result["slug"] == "windows-path-plugin"
    assert [(item["type"], item["name"]) for item in result["import_report"]["imported"]] == [("skill", "windows-path-skill")]
