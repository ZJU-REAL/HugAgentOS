"""Acceptance tests for the no-Docker local/quick-install profile."""
from core.workspace.site_content import branding

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from core.chat.projection.storage import chat_projection_codec
import time

_IS_CE_TREE = not (Path(__file__).resolve().parents[1] / "edition_ee").exists()


def _local_redis_settings(monkeypatch):
    """Point core.foundation.infra.redis at an unconfigured (local-profile) deployment."""
    import core.foundation.infra.redis as rmod

    monkeypatch.setattr(
        rmod, "settings", SimpleNamespace(redis=SimpleNamespace(url="", socket_timeout=30))
    )
    monkeypatch.setattr(rmod, "_redis_pools", type(rmod._redis_pools)())
    monkeypatch.setattr(rmod, "_stream_pools", type(rmod._stream_pools)())
    return rmod


def test_local_profile_never_opens_a_redis_client(monkeypatch):
    rmod = _local_redis_settings(monkeypatch)

    assert rmod.redis_configured() is False
    with pytest.raises(RuntimeError, match="REDIS_URL is not configured"):
        asyncio.run(_open_client(rmod))


async def _open_client(rmod):
    return rmod.get_redis()


def test_seed_builtin_mcp_is_idempotent_and_templates_url(db_session):
    from core.foundation.db.models import AdminMcpServer
    from core.capabilities.mcp.builtin_specs import BUILTIN_MCP_SERVERS
    from core.capabilities.mcp.builtin_servers import seed_builtin_mcp_servers_if_empty
    from extensions.mcp_servers._ports import PORTS

    seeded = seed_builtin_mcp_servers_if_empty(db_session)
    expected_ids = {spec["server_id"] for spec in BUILTIN_MCP_SERVERS if spec["server_id"] in PORTS}
    assert set(seeded) == expected_ids

    # Second call is a no-op (never resurrects rows / double-inserts).
    assert seed_builtin_mcp_servers_if_empty(db_session) == []
    assert db_session.query(AdminMcpServer).count() == len(expected_ids)

    sample_id = next(iter(expected_ids))
    sample = db_session.query(AdminMcpServer).filter_by(server_id=sample_id).one()
    assert sample.transport == "streamable_http"
    assert sample.url.endswith(f":{PORTS[sample_id]}/mcp")


def test_retired_report_export_mcp_is_not_seeded_and_legacy_row_is_pruned(db_session):
    from core.foundation.db.models import AdminMcpServer
    from core.capabilities.mcp.builtin_specs import BUILTIN_MCP_SERVERS
    from core.capabilities.mcp.builtin_servers import prune_removed_builtin_mcp_servers
    from extensions.mcp_servers._ports import PORTS

    assert "report_export_mcp" not in PORTS
    assert "report_export_mcp" not in {str(spec["server_id"]) for spec in BUILTIN_MCP_SERVERS}
    db_session.add(
        AdminMcpServer(
            server_id="report_export_mcp",
            display_name="报告导出",
            transport="streamable_http",
            url="http://mcp:9105/mcp/",
            owner_user_id=None,
            source_plugin=None,
        )
    )
    db_session.commit()

    assert prune_removed_builtin_mcp_servers(db_session) == ["report_export_mcp"]
    assert db_session.query(AdminMcpServer).count() == 0


def test_ce_branding_repairs_persistent_page_config(db_session, monkeypatch):
    from core.foundation.db.models import ContentBlock

    monkeypatch.setattr(
        branding,
        "settings",
        SimpleNamespace(edition=SimpleNamespace(edition="ce")),
    )
    db_session.add(
        ContentBlock(
            id="page_config",
            payload={
                "auth": {"allow_register": True},
                "branding": {
                    "product_name": "旧名称",
                    "product_subtitle": "旧副标题",
                    "page_title": "旧标签",
                    "hero_title": "你好，我是旧名称",
                    "logo_url": "/custom.svg",
                },
                "navigation": {
                    "admin_header": {"title": "旧名称 — 后台管理", "subtitle": "后台管理"},
                    "admin_platform": {"product_name": "旧名称", "config_label": "系统配置"},
                },
            },
        )
    )
    db_session.commit()

    assert branding.enforce_ce_branding(db_session) is True
    row = db_session.query(ContentBlock).filter_by(id="page_config").one()
    assert row.payload["branding"] == {
        "product_name": "HugAgentOS",
        "product_subtitle": "AI 智能助手",
        "page_title": "HugAgentOS",
        "hero_title": "你好，我是 HugAgentOS",
        "logo_url": "/custom.svg",
    }
    assert row.payload["navigation"]["admin_header"]["title"] == "HugAgentOS — 后台管理"
    assert row.payload["navigation"]["admin_platform"]["product_name"] == "HugAgentOS"
    assert row.payload["auth"]["allow_register"] is False
    assert branding.enforce_ce_branding(db_session) is False
    assert branding.is_register_allowed() is False


@pytest.mark.asyncio
async def test_login_page_renders_configured_branding_escaped(monkeypatch):
    import api.routes.v1.login as login
    from starlette.requests import Request

    monkeypatch.setattr(login, "is_register_allowed", lambda: True)
    monkeypatch.setattr(
        login,
        "get_branding_info",
        lambda: {
            "product_name": 'Acme "<b>\'',
            "favicon_url": "/docs/page_config/favicon_bbb.ico",
            "login_logo_url": "/docs/page_config/logo_ccc.png",
            "login_background_url": "/docs/page_config/login_background_ddd.jpg?')x",
        },
    )
    request = Request({"type": "http", "method": "GET", "path": "/login", "headers": [], "query_string": b""})
    html = (await login.login_page(request, redirect="/", error=None, tab=None, reg_error=None)).body.decode()

    assert "hugagentos-logo.png" not in html and "mock-sso-bg-original.png" not in html
    assert 'src="/docs/page_config/logo_ccc.png"' in html
    assert '<link rel="icon" href="/docs/page_config/favicon_bbb.ico"/>' in html
    assert "url('/docs/page_config/login_background_ddd.jpg?%27)x')" in html
    assert "<title>Acme &quot;&lt;b&gt;&#x27;</title>" in html
    assert 'document.title = "Acme \\"\\u003cb>\'";' in html


def test_resolve_login_branding_follows_config():
    from core.workspace.site_content.branding import resolve_login_branding

    stock = resolve_login_branding({})
    assert stock["login_logo_url"] == "/home/hugagentos-logo.png"
    assert stock["login_background_url"] == "/home/mock-sso-bg-original.png"
    # Empty login logo follows the sidebar logo; empty background means none.
    picked = resolve_login_branding({"logo_url": "/x.png", "login_logo_url": "", "login_background_url": ""})
    assert picked["login_logo_url"] == "/x.png" and picked["login_background_url"] == ""
    assert resolve_login_branding({"logo_url": "/x.png", "login_logo_url": "/w.png"})["login_logo_url"] == "/w.png"


@pytest.mark.skipif(not _IS_CE_TREE, reason="the FULL tree ships the organization permission layers")
def test_ce_has_no_optional_organization_permission_layers():
    import importlib.util

    from core.foundation.auth.edition import default_capability_layers_for_user

    # core.foundation.auth.edition is the seam itself; what CE must not have is the package behind it.
    assert importlib.util.find_spec("edition_ee") is None
    assert importlib.util.find_spec("core.foundation.auth.team_permissions") is None
    assert default_capability_layers_for_user(None, "user_ce_admin") == ()


@pytest.mark.asyncio
async def test_local_event_log_blocks_then_wakes_on_append(monkeypatch):
    """The load-bearing risk: a follower must park, then wake on the next event.

    Busy-returning empty would spin the CPU; never waking would leave the UI on
    "starting task" for the whole run — the failure the imitation used to cause.
    """
    import core.runs.events.store as res

    stream = res.LocalRunEventStream(chat_projection_codec())
    await stream.append("run-1", {"type": "content", "_offset": 1})
    cursor = (await stream.read("run-1"))[-1][0]

    async def writer():
        await asyncio.sleep(0.2)
        await stream.append("run-1", {"type": "content", "_offset": 2})

    task = asyncio.create_task(writer())
    started = time.monotonic()
    batch = await stream.wait("run-1", after=cursor, limit=100, timeout_ms=3000)
    waited = time.monotonic() - started
    await task

    assert [event["_offset"] for _cursor, event in batch] == [2]
    assert 0.15 < waited < 1.0, f"should wake on the append, waited {waited:.2f}s"
