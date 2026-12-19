"""The account's cloud connectors: mcp.json projection and their on/off switch here."""
from __future__ import annotations
from typing import Any, Dict, List
from features.desktop.auth import bridge as bridge_auth
import logging
logger = logging.getLogger(__name__)
from features.desktop.bridge import client_state as bridge_client_state
from features.desktop.bridge import identity as bridge_identity

def account_profile(st: Dict[str, Any]) -> str:
    """Profile label of the bridged account (opaque tokens get a deterministic label)."""
    from core.capabilities.reference import profile_id
    from core.capabilities.manifest_protocol import token_subject
    return profile_id(str(st["cloud_base"]), token_subject(str(st.get("token") or "")) or "opaque-subject")

def project_managed_profile(st: Dict[str, Any], manifest: Dict[str, Any]) -> None:
    """Write the account's cloud connector references into mcp.json (managedProfiles)."""
    from features.desktop.capabilities import mcp_json
    from features.desktop.capabilities.paths import capabilities_enabled
    from core.capabilities.reference import cloud_issuer
    if not capabilities_enabled():
        return
    try:
        mcp_json.project_managed_profile(
            account_profile(st),
            cloud_instance_id=cloud_issuer(str(st["cloud_base"])),
            catalog_revision=str(manifest["revision"]),
            servers=list(manifest.get("servers") or []),
            initial_enabled={
                str(s["server_id"]): bool(s.get("enabled", True))
                for s in manifest.get("servers") or []
                if isinstance(s, dict) and s.get("server_id")
            },
        )
    except mcp_json.McpJsonCorrupt as exc:
        logger.error("[cloud-bridge] mcp.json unreadable, projection skipped: %s", exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[cloud-bridge] mcp.json projection failed: %s", exc)

def managed_enabled(st: Dict[str, Any]) -> Dict[str, bool]:
    from features.desktop.capabilities import mcp_json
    from features.desktop.capabilities.paths import capabilities_enabled
    if not capabilities_enabled():
        return {}
    try:
        return mcp_json.managed_enabled(account_profile(st))
    except mcp_json.McpJsonError as exc:
        logger.warning("[cloud-bridge] mcp.json managed flags unavailable: %s", exc)
        return {}

def managed_connectors() -> List[Dict[str, Any]]:
    """云端下发的连接器全集（含本机停用的），供本机能力中心展示。"""
    st = bridge_identity.get_state()
    if not st or not bridge_auth.bridge_enabled():
        return []
    with bridge_client_state.manifest_lock:
        manifest = bridge_client_state.manifest
    if not manifest:
        return []
    enabled = managed_enabled(st)
    out: List[Dict[str, Any]] = []
    for server in manifest.get("servers") or []:
        if not isinstance(server, dict):
            continue
        sid = str(server.get("server_id") or "").strip()
        if not sid:
            continue
        out.append(
            {
                "server_id": sid,
                "display_name": str(server.get("display_name") or sid),
                "description": str(server.get("description") or ""),
                "created_at": server.get("created_at"),
                "enabled": bool(enabled.get(sid, True)),
                "source_plugin": str(server.get("source_plugin") or ""),
                "icon": str(server.get("icon") or ""),
                "tools": [
                    {
                        "name": str(tool.get("name") or ""),
                        "description": str(tool.get("description") or ""),
                    }
                    for tool in server.get("tools") or []
                    if isinstance(tool, dict)
                ],
            }
        )
    return out

def set_managed_connector_enabled(server_id: str, enabled: bool) -> bool:
    """记下用户对某个云端下发连接器的启停，落本机 mcp.json。"""
    from features.desktop.capabilities import mcp_json
    from features.desktop.capabilities.paths import capabilities_enabled
    st = bridge_identity.get_state()
    if not capabilities_enabled() or not bridge_auth.bridge_enabled() or not st:
        return False
    profile = account_profile(st)
    if not profile:
        return False
    try:
        mcp_json.set_managed_enabled(profile, str(server_id), bool(enabled))
    except mcp_json.McpJsonError:
        return False
    return True
