"""Plugin system tests: import Claude Code / Codex / native plugin packages → persist to DB → uninstall."""

import io
import json
import zipfile
from pathlib import Path

import pytest

from core.capabilities.plugins import management as ps
from core.capabilities.plugins.packaging import importer as pi, sources as plugin_sources
from core.capabilities.plugins.packaging.archive import extract_plugin_zip
from core.db.models import AdminMcpServer, AdminSkill, InstalledPlugin
from core.infra.exceptions import BadRequestError
from features.marketplace import plugin_market
from integrations.lark import service as lark_service
from tests.db_support import share_session
from tests.plugin_test_support import _make_standard_plugin, _zip_cc_plugin

OWNER = "test_user_123"


def _make_zip(entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in entries.items():
            zf.writestr(name, body)
    return buf.getvalue()


def test_import_zip_rejects_backslash_path_traversal():
    raw = _make_zip({"plugin.json": json.dumps({"name": "unsafe-plugin"}), "..\\outside.txt": "blocked"})
    with pytest.raises(BadRequestError, match="非法压缩包条目"):
        with extract_plugin_zip(raw):
            pass


def test_long_namespaced_component_ids_remain_unique():
    slug = "petrochemical-product-skills-v1-0"
    skill_ids = {
        plugin_sources.make_skill_id(slug, name, OWNER)
        for name in ("petrochemical-prosperity-analysis", "petrochemical-price-trend", "petrochemical-product-opportunity-analysis")
    }
    server_ids = {
        plugin_sources.make_server_id(slug, name, OWNER)
        for name in ("petrochemical-product-market-data-provider-primary", "petrochemical-product-market-data-provider-secondary")
    }
    assert len(skill_ids) == 3 and len(server_ids) == 2 and all(len(item) <= 63 for item in skill_ids)


def test_global_plugin_visible_to_user(tmp_path, db_session):
    ps.import_plugin_from_zip(db_session, _zip_cc_plugin(tmp_path), owner_user_id=None, secrets={"api_token": "g"})
    items = ps.list_installed(db_session, owner_user_id="random_user", include_global=True)
    g = next((p for p in items if p["slug"] == "hello-toolkit"), None)
    assert g is not None and g["is_global"] is True
    assert ps.list_installed(db_session, owner_user_id="random_user") == []
    detail = ps.get_installed_detail(db_session, g["install_id"], owner_user_id="random_user")
    assert detail["is_global"] is True and len(detail["skills"]) == 2


def test_user_toggle_global_plugin_per_user(tmp_path, db_session):
    from core.capabilities.catalog.overrides import CatalogService
    res = ps.import_plugin_from_zip(db_session, _zip_cc_plugin(tmp_path), owner_user_id=None, secrets={"api_token": "g"})
    sids = [x["id"] for x in res["import_report"]["imported"] if x["type"] == "skill"]
    ps.set_plugin_enabled_for_user(db_session, res["install_id"], enabled=False, user_id="userA")
    ov_a = CatalogService(db_session).get_user_overrides("userA")
    disabled = {o["id"] for o in ov_a.get("skills", []) if o["enabled"] is False}
    assert all(s in disabled for s in sids)
    assert CatalogService(db_session).get_user_overrides("userB").get("skills", []) == []
    assert all(s.is_enabled is True for s in db_session.query(AdminSkill).filter(AdminSkill.skill_id.in_(sids)).all())


def test_publish_zip_to_market_then_install(tmp_path, db_session):
    from features.marketplace.models import PluginMarketPackage
    zip_bytes = _zip_cc_plugin(tmp_path)
    res = ps.publish_plugin_zip_to_market(db_session, zip_bytes)
    assert (res["action"], res["slug"], res["skills_count"]) == ("published", "hello-toolkit", 2)
    assert db_session.query(InstalledPlugin).count() == 0
    m = next((p for p in plugin_market.list_plugins(db_session, owner_user_id=None) if p["slug"] == "hello-toolkit"), None)
    assert m is not None and m["source"] == "uploaded" and m["installed"] is False
    assert len(ps.get_plugin_detail("hello-toolkit", db_session)["skills"]) == 2
    inst = ps.install_plugin(db_session, "hello-toolkit", owner_user_id=None, secrets={"api_token": "x"})
    assert inst["action"] == "installed" and db_session.query(InstalledPlugin).count() == 1
    assert next(p for p in plugin_market.list_plugins(db_session, owner_user_id=None) if p["slug"] == "hello-toolkit")["installed"] is True
    assert ps.publish_plugin_zip_to_market(db_session, zip_bytes)["action"] == "updated"
    ps.delete_market_package(db_session, "hello-toolkit")
    assert db_session.query(PluginMarketPackage).count() == 0 and db_session.query(InstalledPlugin).count() == 1


def test_app_registers_plugin_router():
    from api.app import app
    paths = {r.path for r in app.routes}
    assert {"/v1/plugins", "/v1/plugins/import", "/v1/plugins/feishu-cli/app/status", "/v1/plugins/feishu-cli/app/init", "/v1/plugins/feishu-cli/app/reset"} <= paths


async def test_feishu_plugin_app_routes_delegate_to_lark_service(monkeypatch):
    from api.routes.v1 import plugins as plugin_routes
    calls = []
    class FakeLarkService:
        def app_status(self): calls.append("status"); return {"configured": True, "status": "configured"}
        async def start_app_init(self): calls.append("init"); return {"configured": False, "status": "pending"}
        async def reset_app(self): calls.append("reset"); return {"configured": False, "status": "idle"}
    monkeypatch.setattr(lark_service, "LarkService", FakeLarkService)
    assert (await plugin_routes.get_feishu_app_status(_="admin"))["data"]["configured"] is True
    assert (await plugin_routes.init_feishu_app(_="admin"))["data"]["status"] == "pending"
    assert (await plugin_routes.reset_feishu_app(_="admin"))["data"]["status"] == "idle"
    assert calls == ["status", "init", "reset"]


def test_route_import_and_uninstall_e2e(tmp_path, db_session, monkeypatch):
    from api.app import app
    from core.auth.backend import UserContext, get_current_user
    from core.db.engine import get_db
    from core.db.models import UserShadow
    from fastapi.testclient import TestClient

    db_session.add(UserShadow(user_id=OWNER, username="Tester", extra_data={"can_import_plugin": True}))
    db_session.commit()
    def _override_db(): yield db_session
    app.dependency_overrides[get_current_user] = lambda: UserContext(user_id=OWNER, user_center_id="c1", username="Tester", email="t@e.com")
    app.dependency_overrides[get_db] = _override_db
    share_session(monkeypatch, db_session)
    client = TestClient(app)
    try:
        resp = client.post("/v1/plugins/import", files={"file": ("hello-toolkit.zip", _zip_cc_plugin(tmp_path), "application/zip")}, data={"secrets": json.dumps({"api_token": "sk-e2e"})})
        assert resp.status_code == 201, resp.text
        data = resp.json()["data"]
        assert data["kind"] == "claude"
        install_id, report = data["install_id"], data["import_report"]
        assert len([x for x in report["imported"] if x["type"] == "skill"]) == 2 and len(report["dropped"]) >= 3
        resp = client.get("/v1/plugins/installed")
        assert resp.status_code == 200 and any(it["install_id"] == install_id for it in resp.json()["data"]["items"])
        assert len(db_session.query(AdminSkill).filter(AdminSkill.source_plugin == "hello-toolkit").all()) == 2
        assert client.delete(f"/v1/plugins/installed/{install_id}").status_code == 200
        assert db_session.query(AdminSkill).filter(AdminSkill.source_plugin == "hello-toolkit").count() == 0
    finally:
        app.dependency_overrides.clear()


def test_normalize_standard_plugin(tmp_path):
    np = pi.normalize_plugin_dir(_make_standard_plugin(tmp_path))
    assert (np.kind, np.slug, np.version, np.connection) == ("native", "std-toolkit", "1.2.3", "lark")
    assert np.admin_config and np.admin_config["fields"][0]["key"] == "std.url"
    assert [s["key"] for s in np.required_secrets] == ["api_key"]
    by_name = {m.name: m for m in np.mcp}
    remote, local = by_name["std-remote"], by_name["std-local"]
    assert remote.transport == "streamable_http" and not remote.needs_runtime and remote.display_name == "标准远程" and [t["name"] for t in remote.tools] == ["ping"]
    assert local.transport == "stdio" and local.needs_runtime and local.cwd and "${PLUGIN_ROOT}" not in local.cwd
    assert np.default_enabled["skills"] == ["std-skill"] and np.default_enabled["mcp"] == ["std-remote"]


def test_standard_plugin_import_persists_cwd_and_meta(tmp_path, db_session):
    ps.import_plugin(db_session, _make_standard_plugin(tmp_path), owner_user_id=OWNER, secrets={"api_key": "k"})
    sk = db_session.query(AdminSkill).filter(AdminSkill.source_plugin == "std-toolkit").first()
    assert "${PLUGIN_ROOT}" not in sk.skill_content and "${PLUGIN_DATA}" not in sk.skill_content and "/workspace/skills/" in sk.skill_content
    servers = {m.server_id: m for m in db_session.query(AdminMcpServer).filter(AdminMcpServer.source_plugin == "std-toolkit").all()}
    local = next(m for m in servers.values() if m.transport == "stdio")
    assert (local.extra_config or {}).get("cwd", "").endswith("/srv") and local.is_enabled is False
    remote = next(m for m in servers.values() if m.transport == "streamable_http")
    assert remote.display_name == "标准远程" and [t["name"] for t in (remote.tools_json or [])] == ["ping"]


def test_legacy_topfield_manifest_still_imports(tmp_path):
    pdir = tmp_path / "legacy-pack"
    pdir.mkdir()
    (pdir / "plugin.json").write_text(json.dumps({"name": "legacy-pack", "display_name": "旧版包", "category": "效率工具", "connection": "dingtalk", "mcpServers": {"old-remote": {"transport": "streamable_http", "url": "http://x/mcp/"}}}), encoding="utf-8")
    sk = pdir / "skills" / "legacy-skill"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text("---\nname: legacy-skill\ndescription: legacy demo\n---\n\nBody.\n", encoding="utf-8")
    np = pi.normalize_plugin_dir(pdir)
    assert (np.name, np.category, np.connection, np.mcp[0].transport) == ("旧版包", "效率工具", "dingtalk", "streamable_http")


def test_market_meta_seed_override_and_install(db_session):
    assert plugin_market.resolve_market_meta(db_session, "automation")["display_name"] == "定时任务管理"
    plugin_market.set_market_meta(db_session, "automation", display_name="自动化任务", category="效率")
    meta = plugin_market.resolve_market_meta(db_session, "automation")
    assert meta["display_name"] == "自动化任务" and meta["category"] == "效率"
    items = {it["slug"]: it for it in plugin_market.list_plugins(db_session, owner_user_id=None, include_disabled=True)}
    assert items["automation"]["name"] == "自动化任务"
    ps.install_plugin(db_session, "automation", owner_user_id=None)
    assert db_session.query(InstalledPlugin).filter(InstalledPlugin.install_id == "automation@global").first().name == "自动化任务"
    plugin_market.set_market_meta(db_session, "automation", display_name="", category="")
    assert plugin_market.resolve_market_meta(db_session, "automation")["display_name"] == "定时任务管理"


def test_existing_builtin_installations_receive_default_presentation(db_session):
    from core.capabilities.plugins.management.defaults import backfill_builtin_plugin_presentation
    def add(slug, **values):
        row = InstalledPlugin(install_id=f"{slug}@{OWNER}", slug=slug, owner_user_id=OWNER, **values)
        db_session.add(row)
        return row
    stale = add("browser-automation", name="browser-automation", source="builtin")
    edited = add("automation", name="我的任务", category="", icon="/custom.svg", source="builtin")
    imported = add("email", name="email", source="imported_codex")
    db_session.commit()
    assert backfill_builtin_plugin_presentation(db_session) == 1
    assert (stale.name, stale.category, stale.icon) == ("浏览器自动化", "效率工具", "/home/plugins/browser-automation.svg")
    assert (edited.name, edited.category, edited.icon) == ("我的任务", "", "/custom.svg")
    assert (imported.name, imported.icon) == ("email", None)
    assert backfill_builtin_plugin_presentation(db_session) == 0


def test_every_bundled_plugin_has_a_name_and_an_existing_icon():
    from core.capabilities.constants import BUILTIN_PLUGIN_MARKET_META
    public = Path(__file__).resolve().parents[2] / "frontend/public"
    for plugin_dir in plugin_sources.iter_plugin_dirs():
        meta = BUILTIN_PLUGIN_MARKET_META[plugin_dir.name]
        assert meta["display_name"] and (public / meta["icon"].lstrip("/")).is_file()


def test_market_meta_rejects_unknown_slug(db_session):
    with pytest.raises(Exception):
        plugin_market.set_market_meta(db_session, "no-such-plugin", display_name="x")


def test_installed_meta_owner_guard(tmp_path, db_session):
    install_id = ps.import_plugin(db_session, _make_standard_plugin(tmp_path), owner_user_id=OWNER, secrets={"api_key": "k"})["install_id"]
    out = ps.set_installed_plugin_meta(db_session, install_id, owner_user_id=OWNER, display_name="我的工具箱", category="效率")
    assert out["name"] == "我的工具箱" and out["category"] == "效率"
    with pytest.raises(BadRequestError):
        ps.set_installed_plugin_meta(db_session, install_id, owner_user_id="someone_else", display_name="劫持")


def test_market_meta_icon_validation(db_session):
    plugin_market.set_market_meta(db_session, "automation", icon="/home/mcp/internet.svg")
    assert plugin_market.resolve_market_meta(db_session, "automation")["icon"] == "/home/mcp/internet.svg"
    plugin_market.set_market_meta(db_session, "automation", icon="data:image/svg+xml;base64,PHN2Zy8+")
    assert plugin_market.resolve_market_meta(db_session, "automation")["icon"].startswith("data:image/")
    for bad in ("data:text/html;base64,eA==", "not-an-icon", "data:image/png;base64," + "A" * 300_000):
        with pytest.raises(BadRequestError):
            plugin_market.set_market_meta(db_session, "automation", icon=bad)
    plugin_market.set_market_meta(db_session, "automation", icon="")
    assert plugin_market.resolve_market_meta(db_session, "automation")["icon"] == "/home/plugins/automation.svg"


def test_capability_logo_tool_ownership(tmp_path, db_session):
    from api.routes.v1.catalog import _load_owned_capability_items
    from core.capabilities.catalog.runtime import _public_db_mcp_items
    ps.import_plugin_from_zip(db_session, _zip_cc_plugin(tmp_path), owner_user_id=None, secrets={"api_token": "test"})
    server = db_session.query(AdminMcpServer).filter(AdminMcpServer.source_plugin == "hello-toolkit").first()
    server.tools_json = [{"name": "logo_test_tool", "inputSchema": {"secret": "do-not-expose"}}, {"description": "invalid"}]
    db_session.flush()
    assert next(p for p in ps.list_installed(db_session, owner_user_id=None) if p["slug"] == "hello-toolkit")["tools"] == ["logo_test_tool"]
    assert next(p for p in _public_db_mcp_items(db_session, include_runtime_details=False) if p["id"] == server.server_id)["tools"] == ["logo_test_tool"]
    server.owner_user_id = OWNER
    db_session.flush()
    _, private = _load_owned_capability_items(db_session, OWNER)
    assert next(p for p in private if p["id"] == server.server_id)["tools"] == ["logo_test_tool"]
    _, others = _load_owned_capability_items(db_session, "another-user")
    assert server.server_id not in {p["id"] for p in others}


def test_datasource_connector_is_an_ordinary_catalog_item(db_session):
    from core.capabilities.catalog import runtime
    db_session.add(AdminMcpServer(
        server_id="db_ds1", display_name="数据库：销售库", transport="streamable_http", icon="/home/mcp/database.svg",
        tools_json=[{"name": "ds1__execute_sql"}, {"name": "ds1__list_tables"}],
        extra_config={"datasource_id": "ds1", "managed_by": "datasources", "ds_type": "mysql"}, is_enabled=True,
    ))
    db_session.flush()
    item = next(i for i in runtime._public_db_mcp_items(db_session, include_runtime_details=False) if i["id"] == "db_ds1")
    assert (item["name"], item["icon"], item["tools"], item["enabled"]) == ("数据库：销售库", "/home/mcp/database.svg", ["ds1__execute_sql", "ds1__list_tables"], True)
