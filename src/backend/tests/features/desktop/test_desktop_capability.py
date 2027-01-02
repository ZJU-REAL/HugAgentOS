"""桌面双端能力桥：capability token、连接器绑定以 server_id 为唯一身份、云端清单与网关解析。"""

from __future__ import annotations
from tests.features.desktop.index_fixtures import _capability_index
from features.desktop.bridge import client as bridge_client
from features.desktop.bridge import gateway as bridge_gateway
from features.desktop.bridge import identity as bridge_identity

import asyncio
import time

import pytest
from core.foundation.db.models import AdminMcpServer
from features.desktop.capability import service as cap
from features.desktop.capability import configs as configs
from features.desktop.capability import mcp as mcp_cap
from features.desktop.capability import security as security
from core.capabilities.manifest_protocol import build_manifest, canonical_hash
from sqlalchemy.orm import sessionmaker


def _use_test_database(monkeypatch, db_session):
    factory = sessionmaker(bind=db_session.get_bind())
    monkeypatch.setattr(security, "SessionLocal", factory)
    monkeypatch.setattr(mcp_cap, "SessionLocal", factory)
    monkeypatch.setattr(configs, "SessionLocal", factory)
    # A different database: drop the process-level authorization snapshots.
    cap.invalidate_model_gateway_cache()
    with configs._effective_lock:
        configs._effective_cache.clear()


@pytest.fixture(autouse=True)
def _fixed_secret(monkeypatch):
    """token 测试只关心 HMAC 逻辑，密钥直接注入进程缓存（绕开 DB get-or-create）。"""
    monkeypatch.setattr(cap, "_secret_cache", "ab" * 32)
    yield


def _mcp_row(server_id, **fields):
    return AdminMcpServer(
        server_id=server_id,
        **{
            "display_name": server_id,
            "transport": "streamable_http",
            "url": "https://mcp.example/mcp",
            "is_enabled": True,
            "tools_json": [],
            **fields,
        },
    )


def _issue_test_token(monkeypatch, ttl_s=600):
    from core.foundation.auth.login import session

    monkeypatch.setattr(session.process_state(), 'MEMORY_SESSIONS', {})
    monkeypatch.setattr(session, "_use_memory_store", lambda: True)
    cookie = asyncio.run(
        session.create_session({"user_id": "user-1", "user_center_id": "center-1"})
    )
    digest = session.hash_token(cookie)
    return cap.issue_capability_token(
        "user-1",
        ttl_s=ttl_s,
        device_id="test-device",
        issuer="https://test.example",
        session_hash=digest,
        user_center_id="center-1",
        authorization_epoch=cap.session_authorization_epoch(
            session.process_state().MEMORY_SESSIONS[digest]["payload"]
        ),
    )


def _verify_test_token(token):
    return asyncio.run(
        cap.verify_capability_token(token, device_id="test-device", issuer="https://test.example")
    )


def test_token_tamper_rejected(monkeypatch):
    token = _issue_test_token(monkeypatch)["token"]
    prefix, body, sig = token.split(".", 2)
    assert _verify_test_token(f"{prefix}.{body}x.{sig}") is None
    assert _verify_test_token(f"{prefix}.{body}.{'0' * len(sig)}") is None
    assert _verify_test_token("") is None
    assert _verify_test_token("garbage") is None


def test_token_expiry(monkeypatch):
    token = _issue_test_token(monkeypatch, ttl_s=61)["token"]
    assert token.startswith("dcap2.") and _verify_test_token(token) == "user-1"
    real_time = time.time
    monkeypatch.setattr(time, "time", lambda: real_time() + 7200)
    assert _verify_test_token(token) is None


def _activate_bridge(monkeypatch, servers):
    """把桥置为激活态并注入假 manifest（绕开网络与 DB）。"""
    monkeypatch.setattr('features.desktop.auth.bridge.bridge_enabled', lambda: True)
    manifest = build_manifest(servers)
    monkeypatch.setattr(bridge_client, 'get_cached_manifest', lambda: manifest)
    monkeypatch.setattr(
        bridge_identity,
        'get_state',
        lambda: {
            "cloud_base": "https://cloud.example",
            "token": "dcap1.x.y",
            "expires_at": time.time() + 3600,
        },
    )
    monkeypatch.setattr(
        bridge_gateway,
        'local_server_ids',
        lambda: {"internet_search", "web_fetch", "sites-site_publish", "skill-manager-skill_manager"},
    )


def _cloud_server(server_id, source_plugin, tool_name):
    tools = [
        {
            "name": tool_name,
            "description": f"Dynamic schema for {tool_name}",
            "inputSchema": {"type": "object", "properties": {}},
        }
    ]
    return {
        "server_id": server_id,
        "source_plugin": source_plugin,
        "tools": tools,
        "schema_hash": canonical_hash(tools),
    }


_CLOUD_SERVERS = [
    _cloud_server("internet_search", None, "internet_search"),
    _cloud_server(
        "industry-knowledge-center-ai_chain_information_mcp", "industry-knowledge-center", "ai_chain_information"
    ),
    _cloud_server("skill-manager-skill_manager", "skill-manager", "skill_manager"),
    _cloud_server("sites-site_publish", "sites", "site_publish"),
    _cloud_server("web_fetch", None, "fetch_webpage"),
]


def test_apply_merges_cloud_and_suppresses_local(monkeypatch):
    _activate_bridge(monkeypatch, _CLOUD_SERVERS)
    out = bridge_gateway.apply_to_enabled_mcp_ids(
        ["internet_search", "web_fetch", "sites-site_publish", "skill-manager-skill_manager"]
    )
    # 云端 id 注入；同一 server_id 的云端与本机候选只留一条绑定
    assert sorted(out) == sorted(server["server_id"] for server in _CLOUD_SERVERS)
    assert bridge_gateway.apply_to_enabled_mcp_ids(list(out)) == out


def test_apply_noop_when_bridge_inactive(monkeypatch):
    monkeypatch.setattr('features.desktop.auth.bridge.bridge_enabled', lambda: False)
    assert bridge_gateway.apply_to_enabled_mcp_ids(["web_fetch"]) == ["web_fetch"]


def test_cloud_gateway_configs_shape(monkeypatch):
    _activate_bridge(monkeypatch, _CLOUD_SERVERS)
    cfgs = bridge_gateway.cloud_gateway_mcp_configs()
    sid = "industry-knowledge-center-ai_chain_information_mcp"
    assert sid in cfgs
    cfg = cfgs[sid]
    assert cfg["transport"] == "streamable_http"
    assert cfg["url"] == f"https://cloud.example/api/v1/desktop/capability/gateway/{sid}/call"
    assert cfg["headers"]["Authorization"].startswith("Bearer ")
    assert cfg["schema_source"] == "cloud_manifest"
    assert cfg["manifest_revision"]
    assert cfg["manifest_tools"][0]["name"] == "ai_chain_information"
    assert cfg["schema_hash"]
    # 同名本机候选不再阻止已选中的云端配置
    assert cfgs["web_fetch"]["schema_source"] == "cloud_manifest"
    # 正式站点只能云端托管，因此必须生成网关配置并标出提供它的插件。
    assert cfgs["sites-site_publish"]["gateway_plugin"] == "sites"


def test_capability_manifest_contains_current_sanitized_schemas(monkeypatch, db_session):
    _use_test_database(monkeypatch, db_session)
    row = _mcp_row(
        "private-search",
        url="https://mcp.example/mcp?api_key=must-not-leak",
        headers={"Authorization": "encrypted-secret"},
        tools_json=[
            {
                "name": "search",
                "description": "Search documents",
                "inputSchema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
                "annotations": {
                    "readOnlyHint": True,
                    "privateExtension": "must-not-leak",
                },
                "credential": "must-not-leak",
            }
        ],
    )
    db_session.add(row)
    db_session.commit()
    monkeypatch.setattr(
        mcp_cap,
        "_user_capability_configs",
        lambda _uid, **_kwargs: (
            ["private-search"],
            ["private-search"],
            {
                "private-search": {
                    "transport": "streamable_http",
                    "url": row.url,
                    "headers": {"Authorization": "real-secret"},
                }
            },
        ),
    )

    manifest = cap.build_user_capability_manifest("user-1")

    assert manifest["version"] == 2
    assert len(manifest["revision"]) == 64
    server = manifest["servers"][0]
    assert len(server["schema_hash"]) == 64
    assert server["tools"][0]["inputSchema"]["required"] == ["query"]
    assert server["tools"][0]["annotations"] == {"readOnlyHint": True}
    serialized = __import__("json").dumps(manifest)
    assert "must-not-leak" not in serialized
    assert "real-secret" not in serialized
    assert "mcp.example" not in serialized


def test_resolve_gateway_tool_rejects_a_stale_schema(monkeypatch, db_session):
    from core.capabilities.manifest_protocol import CapabilityManifestStaleError

    _use_test_database(monkeypatch, db_session)
    tools = [
        {
            "name": "allowed_tool",
            "description": "Allowed tool",
            "inputSchema": {"type": "object", "properties": {}},
        }
    ]
    db_session.add(_mcp_row("allowed-server", tools_json=tools))
    db_session.commit()
    monkeypatch.setattr(
        mcp_cap,
        "resolve_gateway_target",
        lambda uid, sid: (
            {"transport": "streamable_http", "url": "https://mcp.example/mcp"}
            if (uid, sid) == ("user-1", "allowed-server")
            else None
        ),
    )

    call = ("user-1", "allowed-server", "allowed_tool")
    assert cap.resolve_gateway_tool(*call, schema_hash=canonical_hash(tools)) is not None
    with pytest.raises(CapabilityManifestStaleError):
        cap.resolve_gateway_tool(*call, schema_hash="0" * 64)


def test_fresh_manifests_bypass_worker_mcp_caches(monkeypatch, db_session):
    from core.capabilities.mcp import configured_servers

    _use_test_database(monkeypatch, db_session)
    monkeypatch.setattr(configured_servers, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    workers = [configured_servers.McpServerConfigService(), configured_servers.McpServerConfigService()]
    row = _mcp_row("shared-new")
    db_session.add(row)
    db_session.commit()
    for worker in workers:
        assert "shared-new" in worker.get_all_servers()
    db_session.delete(row)
    db_session.commit()
    for worker in workers:
        monkeypatch.setattr(configured_servers.McpServerConfigService, "_instance", worker)
        assert [s["server_id"] for s in cap.build_user_capability_manifest("user-1", use_cache=False)["servers"]] == ["hugagent-space-files"]


def test_other_users_private_connector_does_not_change_manifest(monkeypatch, db_session):
    from core.capabilities.mcp import configured_servers

    _use_test_database(monkeypatch, db_session)
    monkeypatch.setattr(configured_servers, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    monkeypatch.setattr(
        configured_servers.McpServerConfigService, "_instance", configured_servers.McpServerConfigService()
    )
    before = cap.build_user_capability_manifest("user-1", use_cache=False)
    db_session.add(_mcp_row("other-private", owner_user_id="user-2"))
    db_session.commit()
    assert cap.build_user_capability_manifest("user-1", use_cache=False) == before
    assert len(cap.build_user_capability_manifest("user-2", use_cache=False)["servers"]) == 2
