"""Built-in MCP requests must not incur an HTTP redirect."""
from core.capabilities.mcp.server_config import rewrite_builtin_mcp_host


def test_external_paths_and_queries_are_preserved():
    external = "https://example.com/mcp/?tenant=a"
    assert rewrite_builtin_mcp_host(external) == external
    assert rewrite_builtin_mcp_host("http://mcp:9106/custom/?tenant=a").endswith("/custom/?tenant=a")


def test_local_seed_uses_canonical_endpoint(db_session, monkeypatch):
    from core.foundation.config.settings import settings
    from core.capabilities.mcp import server_config
    from core.capabilities.mcp.builtin_servers import seed_builtin_mcp_servers_if_empty
    from core.foundation.db.models import AdminMcpServer

    from dataclasses import replace

    local = replace(settings, server=replace(settings.server, mcp_host="127.0.0.1"))
    monkeypatch.setattr("core.foundation.config.settings.settings", local)
    monkeypatch.setattr(server_config, "settings", local)
    assert seed_builtin_mcp_servers_if_empty(db_session)
    for row in db_session.query(AdminMcpServer).all():
        assert row.url.startswith("http://127.0.0.1:")
        assert row.url.endswith("/mcp")
        assert server_config.server_config(row)["url"] == row.url
