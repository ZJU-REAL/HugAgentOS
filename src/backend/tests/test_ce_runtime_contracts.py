"""Regression tests for CE-only runtime seams."""

import inspect
import json
import re
from pathlib import Path
from types import SimpleNamespace

from api.routes.v1.auth import router as auth_router
from api.routes.v1.users import router as users_router
from cli import build_parser, configure_model
from core.models import repository as model_repository
from core.capabilities.constants import DEFAULT_BOOTSTRAP_MARKER_ID


def test_ce_has_no_commercial_license_package():
    import importlib.util

    assert importlib.util.find_spec("core.licensing") is None


def test_ce_has_no_enterprise_modules_or_model_exports():
    import importlib.util

    import core.foundation.db.models as models

    for module_name in (
        "edition_ee",
        "features.knowledge.dify_kb",
        "core.foundation.auth.team_permissions",
        "core.services.team_service",
        "core.foundation.db.repository.team",
    ):
        try:
            spec = importlib.util.find_spec(module_name)
        except ModuleNotFoundError as exc:
            # A removed parent package also makes this enterprise path unavailable.
            assert exc.name and (module_name == exc.name or module_name.startswith(exc.name + "."))
            spec = None
        assert spec is None
    for model_name in (
        "Team",
        "TeamMember",
        "TeamFolder",
        "Role",
        "RoleAssignment",
        "InviteCode",
        "MarketplaceVisibilityGrant",
        "ChatSessionUserState",
    ):
        assert not hasattr(models, model_name)


def test_ce_runtime_sources_have_no_commercial_symbols():
    backend = Path(__file__).resolve().parents[1]
    pattern = re.compile(
        r"\b(?:TeamMember|TeamFolder|team_id|team_folder_id|"
        r"linked_team_folder_id|share_scope|grant_team_ids|team_read|team_edit|"
        r"space_list_team_files|stage_team_file|resolve_team_file_permission|"
        r"require_team_file_permission|team_cache_dir|team_folders)\b|"
        r"/v1/(?:me/teams|my-teams|teams)(?:/|\b)|\bkind=team\b"
    )
    hits = []
    for relative_root in ("api", "core", "extensions", "orchestration"):
        for path in (backend / relative_root).rglob("*.py"):
            for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line):
                    hits.append(f"{path.relative_to(backend)}:{line_no}")
    assert hits == []


def test_ce_openapi_and_tables_have_no_organization_contracts():
    from api.app import app
    from core.foundation.db.engine import Base

    openapi = app.openapi()
    paths = set(openapi["paths"])
    assert "/v1/chats/{chat_id}/share" not in paths
    assert not any(
        path == prefix or path.startswith(prefix + "/")
        for path in paths
        for prefix in ("/v1/me/teams", "/v1/my-teams", "/v1/teams")
    )
    openapi_text = json.dumps(openapi, ensure_ascii=False).lower()
    for term in (
        "team_id",
        "team_folder_id",
        "share_scope",
        "team_read",
        "team_edit",
        "团队",
    ):
        assert term not in openapi_text
    agent_properties = openapi["components"]["schemas"]["AgentCreateRequest"]["properties"]
    assert "team_id" not in agent_properties
    kb_properties = openapi["components"]["schemas"]["CreateKBSpaceRequest"]["properties"]
    assert "grant_team_ids" not in kb_properties
    assert "chat_session_user_states" not in Base.metadata.tables
    forbidden_columns = {
        "artifacts": {"team_id", "team_folder_id"},
        "chat_sessions": {"share_scope"},
        "marketplace_listing_states": {"visibility"},
        "projects": {"team_id", "linked_team_folder_id"},
        "user_agents": {"team_id"},
    }
    for table_name, names in forbidden_columns.items():
        assert not (set(Base.metadata.tables[table_name].columns.keys()) & names)


def test_ce_auth_router_keeps_local_session_contract():
    paths = {route.path for route in auth_router.routes}
    assert {
        "/v1/auth/ticket/exchange",
        "/v1/auth/session/check",
        "/v1/auth/logout",
    } <= paths


def test_ce_user_router_exposes_self_service_password_change():
    paths = {route.path for route in users_router.routes}
    assert "/v1/me/password" in paths
    assert "/v1/me/onboarding/complete" in paths


def test_dingtalk_status_env_does_not_import_ee_sandbox_module(monkeypatch, tmp_path):
    import integrations.dingtalk.environment as _common_account_env
    import integrations.dingtalk.storage as _common_credentials
    from integrations.dingtalk.service import _dws_env

    monkeypatch.setattr(_common_credentials, "dws_home_dir", lambda _user_id: tmp_path / "dws-home")
    monkeypatch.setattr(
        _common_account_env,
        "dws_extra_envs",
        lambda: {"DWS_TRUSTED_DOMAINS": "*.dingtalk.com"},
    )

    env = _dws_env("ce-user")

    assert env["HOME"] == str(tmp_path / "dws-home")
    assert env["DWS_TRUSTED_DOMAINS"] == "*.dingtalk.com"


def test_ce_ignores_stale_query_database_builtin(db_session, monkeypatch):
    from core.capabilities.catalog.public_catalog import get_runtime_catalog, invalidate_runtime_catalog_cache
    from core.foundation.db.models import AdminMcpServer
    from core.capabilities.mcp import configured_servers
    from core.capabilities.mcp.builtin_servers import prune_removed_builtin_mcp_servers
    from core.capabilities.mcp.configured_servers import McpServerConfigService
    from extensions.mcp_servers._ports import PORTS

    assert "query_database" not in PORTS
    db_session.add_all(
        [
            AdminMcpServer(
                server_id="query_database",
                display_name="Legacy database query",
                transport="streamable_http",
                url="http://mcp:9101/mcp/",
                is_enabled=True,
            ),
            AdminMcpServer(
                server_id="custom_remote_mcp",
                display_name="Custom remote MCP",
                transport="streamable_http",
                url="https://mcp.example.com/mcp/",
                is_enabled=True,
            ),
        ]
    )
    db_session.commit()
    monkeypatch.setattr(configured_servers, "SessionLocal", lambda: db_session)

    servers = McpServerConfigService().get_all_servers(enabled_only=True)

    assert "query_database" not in servers
    assert "custom_remote_mcp" in servers

    invalidate_runtime_catalog_cache()
    catalog = get_runtime_catalog(db_session)
    catalog_mcp_ids = {item["id"] for item in catalog["mcp"]}
    assert "query_database" not in catalog_mcp_ids
    assert "custom_remote_mcp" in catalog_mcp_ids

    assert prune_removed_builtin_mcp_servers(db_session) == ["query_database"]
    assert db_session.get(AdminMcpServer, "query_database") is None
    assert db_session.get(AdminMcpServer, "custom_remote_mcp") is not None


def test_ce_local_launcher_covers_default_plugin_mcp_servers():
    from cli import _default_plugins
    from extensions.mcp_servers._launcher import PORTS as LAUNCHER_PORTS
    from extensions.mcp_servers._ports import PORTS, package_name

    assert _default_plugins() == ["automation", "skill-manager", "sites", "visualize"]
    assert {
        "automation_task": 9108,
        "skill_manager": 9112,
        "site_publish": 9113,
    }.items() <= PORTS.items()
    assert package_name("site_publish") == "site_publish_mcp"
    assert LAUNCHER_PORTS["site_publish_mcp"] == 9113


def test_ce_fresh_database_bootstraps_default_plugins(db_session):
    from core.foundation.db.models import AdminMcpServer, ContentBlock, InstalledPlugin
    from core.capabilities.plugins import management as plugin_service

    assert plugin_service.ensure_default_plugins_bootstrapped(db_session) is True
    installs = db_session.query(InstalledPlugin).filter(InstalledPlugin.owner_user_id.is_(None))
    assert {row.slug for row in installs.all()} == {
        "automation",
        "skill-manager",
        "sites",
        "visualize",
    }
    assert {
        row.source_plugin
        for row in db_session.query(AdminMcpServer)
        .filter(AdminMcpServer.source_plugin.is_not(None))
        .all()
    } == {"automation", "skill-manager", "sites"}
    marker = db_session.get(ContentBlock, DEFAULT_BOOTSTRAP_MARKER_ID)
    assert marker.payload["plugins"] == ["automation", "skill-manager", "sites", "visualize"]
    assert plugin_service.ensure_default_plugins_bootstrapped(db_session) is False


def test_ce_launcher_and_catalog_cover_core_mcp_servers():
    from core.capabilities.mcp.builtin_specs import BUILTIN_MCP_SERVERS
    from extensions.mcp_servers._launcher import PORTS as LAUNCHER_PORTS
    from extensions.mcp_servers._ports import PORTS, package_name

    expected = {
        "retrieve_dataset_content": 9100,
        "internet_search": 9102,
        "web_fetch": 9106,
    }
    assert expected.items() <= PORTS.items()
    assert {
        package_name(server_id): port for server_id, port in expected.items()
    }.items() <= LAUNCHER_PORTS.items()

    specs = {str(item["server_id"]): item for item in BUILTIN_MCP_SERVERS}
    assert expected.keys() <= specs.keys()
    assert all(specs[server_id]["is_enabled"] is True for server_id in expected)


def test_ce_fresh_database_seeds_core_mcp_servers_enabled(db_session):
    from core.foundation.db.models import AdminMcpServer
    from core.capabilities.mcp.builtin_servers import seed_builtin_mcp_servers_if_empty

    expected = {
        "retrieve_dataset_content",
        "internet_search",
        "web_fetch",
    }
    seeded = set(seed_builtin_mcp_servers_if_empty(db_session))
    rows = {
        row.server_id: row
        for row in db_session.query(AdminMcpServer)
        .filter(AdminMcpServer.server_id.in_(expected))
        .all()
    }

    assert expected <= seeded
    assert expected == rows.keys()
    assert all(row.is_enabled is True for row in rows.values())


def test_onboard_cli_has_safe_context_window_default():
    args = build_parser().parse_args(["onboard"])
    assert args.model_context_length == 32768
    assert args.host == "127.0.0.1"


def test_serve_cli_accepts_explicit_public_bind():
    args = build_parser().parse_args(["serve", "--host", "0.0.0.0"])
    assert args.host == "0.0.0.0"


def test_configure_chat_model_persists_context_window(monkeypatch):
    from core.foundation.db import engine

    class FakeDb:
        closed = False

        def close(self):
            self.closed = True

    db = FakeDb()
    captured = {}

    def fake_create_provider(_db, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(provider_id="provider-test")

    monkeypatch.setattr(engine, "SessionLocal", lambda: db)
    monkeypatch.setattr(model_repository, "create_provider", fake_create_provider)
    monkeypatch.setattr(model_repository, "assign_role", lambda *args, **kwargs: None)

    configure_model(
        "http://model.example/v1",
        "test-key",
        "test-model",
        test=False,
        context_length=65536,
    )

    assert captured["extra_config"] == {"context_length": 65536}
    assert db.closed is True


def test_ce_schema_has_no_ontology_tables():
    import core.foundation.db.models  # noqa: F401  register all model metadata
    from core.foundation.db.engine import Base
    from core.foundation.db.upgrades.ontology_retirement import ONTOLOGY_TABLES

    assert not set(ONTOLOGY_TABLES) & set(Base.metadata.tables)


def test_ce_ontology_runtime_is_always_off():
    from core.ontology.review import output_review_state
    from core.ontology.enforcement import runtime_pack
    from core.ontology.enforcement import runtime_policy

    enabled, runtime = runtime_policy.build_user_ontology_runtime(user_id="u", task="t")
    assert enabled is False
    assert runtime == runtime_policy.disabled_ontology_runtime()
    assert runtime_pack.activate_runtime_for_asset(runtime, kind="skill", asset_id="s") == []
    assert runtime_pack.render_runtime_prompt(runtime) == ""
    assert output_review_state.claim_output_review(runtime, owner="o") is False


def test_ce_schema_can_create_without_enterprise_foreign_keys(db_session):
    """The fixture's create_all() is the assertion; keep one explicit DB touch."""
    assert db_session.execute(__import__("sqlalchemy").text("SELECT 1")).scalar_one() == 1


def test_ce_site_contract_has_no_organization_scope():
    from api.app import app
    from core.foundation.db.engine import Base

    schemas = app.openapi()["components"]["schemas"]
    assert "team_id" not in schemas["UpdateSiteRequest"]["properties"]
    assert "team_id" not in schemas["PublishBody"]["properties"]
    assert "team_id" not in Base.metadata.tables["sites"].columns


def test_ce_site_publish_tool_has_no_organization_parameter():
    from extensions.mcp_servers.site_publish_mcp.server import publish_site

    assert "team_id" not in inspect.signature(publish_site).parameters


def test_ce_site_publish_callback_uses_desktop_listener(monkeypatch):
    from extensions.mcp_servers.site_publish_mcp import impl

    monkeypatch.delenv("BACKEND_INTERNAL_URL", raising=False)
    monkeypatch.delenv("BACKEND_PORT", raising=False)
    monkeypatch.setenv("PORT", "32101")

    assert impl._backend_url() == "http://127.0.0.1:32101"


def test_ce_registers_native_api_key_routes():
    from api.app import app

    paths = app.openapi()["paths"]
    assert {"get", "post"} <= set(paths["/v1/me/api-keys"])
    assert "get" in paths["/v1/me/api-keys/{key_id}/reveal"]
    assert {"patch", "delete"} <= set(paths["/v1/me/api-keys/{key_id}"])


def test_ce_opensandbox_provider_is_shared_runtime(monkeypatch):
    from core.workspace.sandbox.providers.edition import PersistentSandboxProvider
    from core.workspace.sandbox.providers.opensandbox.provider import OpenSandboxProvider

    from core.workspace.sandbox.spaces.grant_check import SpaceSandboxMixin

    assert issubclass(PersistentSandboxProvider, OpenSandboxProvider)
    assert issubclass(PersistentSandboxProvider, SpaceSandboxMixin)
    assert PersistentSandboxProvider.workspace_mount_names == SpaceSandboxMixin.workspace_mount_names
    assert OpenSandboxProvider.workspace_mount_names == ("myspace", "skills", ".skills")


def test_ce_factory_selects_opensandbox_without_enterprise_code(monkeypatch):
    from types import SimpleNamespace
    from core.workspace.sandbox import factory
    from core.workspace.sandbox.providers.opensandbox.provider import OpenSandboxProvider

    from core.workspace.sandbox.providers.edition import PersistentSandboxProvider

    monkeypatch.setattr(factory, "settings", SimpleNamespace(sandbox=SimpleNamespace(provider="opensandbox")))
    factory.reset_provider_cache()
    try:
        ordinary = factory.get_sandbox_provider()._ordinary
        assert type(ordinary) is PersistentSandboxProvider
        assert isinstance(ordinary, OpenSandboxProvider)
    finally:
        factory.reset_provider_cache()


def _personal_name_migration():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    return ScriptDirectory.from_config(config).get_revision("ce_0018").module


def test_ce_personal_name_migration_after_current_baseline(monkeypatch):
    import sqlalchemy as sa
    from core.foundation.db.edition import ce_create_all
    from core.foundation.db.constants import PERSONAL_FILE_INDEX_NAMES

    migration = _personal_name_migration()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        ce_create_all(connection)
        monkeypatch.setattr(migration.op, "get_bind", lambda: connection)
        migration.upgrade()
        indexes = {item["name"]: item for item in sa.inspect(connection).get_indexes("artifacts")}
        assert all(indexes[name]["unique"] for name in PERSONAL_FILE_INDEX_NAMES)
    engine.dispose()


def test_ce_personal_name_migration_builds_indexes_and_rejects_duplicates(monkeypatch):
    import pytest
    import sqlalchemy as sa
    from core.foundation.db.constants import PERSONAL_FILE_INDEX_NAMES

    migration = _personal_name_migration()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE artifacts (user_id TEXT, user_folder_id TEXT, filename TEXT, deleted_at TEXT)"
        )
        monkeypatch.setattr(migration.op, "get_bind", lambda: connection)
        migration.upgrade()
        indexes = {item["name"] for item in sa.inspect(connection).get_indexes("artifacts")}
        assert set(PERSONAL_FILE_INDEX_NAMES) <= indexes
        for name in PERSONAL_FILE_INDEX_NAMES:
            connection.exec_driver_sql("DROP INDEX " + name)
        connection.exec_driver_sql(
            "INSERT INTO artifacts (user_id,filename) VALUES ('u','same.txt'),('u','same.txt')"
        )
        with pytest.raises(RuntimeError, match="duplicate names"):
            migration.upgrade()
    engine.dispose()
