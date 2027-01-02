"""Cloud plugin-manager marketplace and bundle contracts. Lifecycle tests live in tests/capabilities/test_*management*.py."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

import core.foundation.db.engine as dbe
from tests.db_support import session_factory, share_factory

OWNER = "pm_test_user"
BUNDLE_ROOT = Path(__file__).resolve().parents[1] / "extensions/plugins" / "marketplace"
BUNDLE_DIR = BUNDLE_ROOT / "plugin-manager"

@pytest.fixture()
def pm_env(tmp_path, monkeypatch):
    """Bind SessionLocal to an isolated sqlite file DB; point the artifact store at tmp; allow capabilities."""
    url = f"sqlite:///{tmp_path}/pm.db"
    engine = create_engine(url)
    dbe.Base.metadata.create_all(engine)
    TestSession = session_factory(engine)
    share_factory(monkeypatch, TestSession)

    from core.workspace.files.artifacts import store

    art_dir = tmp_path / "artifacts"
    art_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(store, "_STORE_DIR", art_dir)

    import core.foundation.auth.capabilities as caps

    monkeypatch.setattr(
        caps,
        "resolve_user_capabilities",
        lambda db, uid: {"can_import_plugin": True, "can_install_market_plugin": True, "can_add_skill": True},
    )

    return SimpleNamespace(engine=engine, Session=TestSession)

def test_bundle_manifest_is_wellformed():
    manifest = json.loads((BUNDLE_DIR / "plugin.json").read_text(encoding="utf-8"))
    mcp_json = json.loads((BUNDLE_DIR / "mcp.json").read_text(encoding="utf-8"))

    assert manifest["name"] == "plugin-manager"
    ext_mcp = manifest["extensions"]["org.hugagent"]["mcp"]
    assert set(ext_mcp) == set(mcp_json["mcpServers"]), "扩展段的服务名必须与 mcp.json 一一对应"
    assert mcp_json["mcpServers"]["plugin_manager"]["url"] == "http://mcp:9116/mcp"

    from extensions.mcp_servers.plugin_manager_mcp import server

    declared = {t["name"] for t in ext_mcp["plugin_manager"]["tools"]}
    actual = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert declared == actual
    assert len(actual) == 8

    assert (BUNDLE_DIR / "skills" / "plugin-creator" / "SKILL.md").is_file()
    assert (BUNDLE_DIR / "skills" / "plugin-creator" / "scripts" / "validate_plugin.py").is_file()

def test_shipped_validator_accepts_all_real_bundles():
    import subprocess
    import sys

    script = BUNDLE_DIR / "skills" / "plugin-creator" / "scripts" / "validate_plugin.py"
    for bundle in sorted(p for p in BUNDLE_ROOT.iterdir() if (p / "plugin.json").is_file()):
        r = subprocess.run(
            [sys.executable, str(script), str(bundle)], capture_output=True, text=True
        )
        assert r.returncode == 0, f"{bundle.name} 未通过自检：\n{r.stdout}\n{r.stderr}"

def test_search_plugin_market_lists_builtin_bundles(pm_env):
    from extensions.mcp_servers.plugin_manager_mcp import impl

    res = impl.search_plugin_market(user_id=OWNER)
    assert res["ok"], res
    slugs = {p["slug"] for p in res["plugins"]}
    assert {"agent-manager", "plugin-manager", "skill-manager"} <= slugs

    narrowed = impl.search_plugin_market(user_id=OWNER, query="__no_such_plugin__")
    assert narrowed["count"] == 0

def test_get_plugin_info_previews_components(pm_env):
    from extensions.mcp_servers.plugin_manager_mcp import impl

    res = impl.get_plugin_info(user_id=OWNER, slug="agent-manager")
    assert res["ok"], res
    assert res["installed"] is False
    assert len(res["skills"]) == 1
    assert len(res["mcp_servers"]) == 1
    assert len(res["mcp_servers"][0]["tools"]) == 8

    impl.install_plugin(user_id=OWNER, slug="agent-manager")
    assert impl.get_plugin_info(user_id=OWNER, slug="agent-manager")["installed"] is True
    unknown = impl.get_plugin_info(user_id=OWNER, slug="__nope__")
    assert not unknown["ok"] and unknown["message"].startswith("❌")

def test_server_tools_forward_user_header(pm_env, monkeypatch):
    from extensions.mcp_servers.plugin_manager_mcp import server

    captured = {}

    def _fake(user_id, kind):
        captured["user_id"] = user_id
        return {"ok": True, "plugins": [], "count": 0, "message": ""}

    from core.capabilities.plugins.management import cloud as cloud_management
    monkeypatch.setattr(cloud_management, "list_installed", _fake)
    handler = server.mcp._tool_manager.get_tool("list_plugins").fn

    ctx = SimpleNamespace(
        request_context=SimpleNamespace(
            request=SimpleNamespace(headers={"x-current-user-id": OWNER})
        )
    )
    asyncio.run(handler(ctx=ctx))
    assert captured["user_id"] == OWNER

    captured.clear()
    asyncio.run(handler(ctx=None))
    assert captured["user_id"] == ""
