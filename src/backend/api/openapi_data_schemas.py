"""
Centralized schema registry for the `data` field of the unified response envelope.

Provides:
    * DATA_COMPONENTS — reusable JSON-Schema components injected under openapi.components.schemas.
    * DATA_SCHEMAS    — (METHOD, PATH) → JSON Schema mapping for the `data` field.

Consumed by `_build_custom_openapi()` in `api/openapi.py`.
"""

from typing import Any, Dict, Tuple

# Boolean permission flags serialized by GET /v1/me (and /v1/auth/session/check).
# Mirrors core.auth.constants.BOOL_CAPABILITY_DEFAULTS; kept literal so this module
# stays import-light (a test asserts the two stay in sync).
_CAPABILITY_FLAGS: Tuple[str, ...] = (
    "lab_enabled",
    "sites_enabled",
    "can_use_api_key",
    "can_add_skill",
    "can_install_market_skill",
    "can_add_mcp",
    "can_install_market_mcp",
    "can_import_plugin",
    "can_install_market_plugin",
    "can_add_agent",
    "can_install_market_agent",
    "can_create_private_kb",
    "can_create_public_kb",
    "can_create_channel_bot",
    "can_switch_model",
    "can_use_voice",
    "can_use_evaluation",
    "can_use_memory",
    "can_use_evolution",
    "can_run_autonomous_loop",
    "can_manage_chat_modes",
    "can_use_intent_router",
    "can_switch_chat_mode",
    "can_use_personal_agent",
    "can_system_config",
    "can_security_view",
)

_TYPE_SPECS: Dict[str, Dict[str, Any]] = {
    "s": {"type": "string"},
    "i": {"type": "integer"},
    "ni": {"type": "integer", "nullable": True},
    "n": {"type": "number"},
    "b": {"type": "boolean"},
    "dt": {"type": "string", "format": "date-time"},
    "any": {"type": "object", "additionalProperties": True},
    "arr": {"type": "array"},
    "s[]": {"type": "array", "items": {"type": "string"}},
    "any[]": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
    "obj[]": {"type": "array", "items": {"type": "object"}},
}


def _spec(val: Any) -> Dict[str, Any]:
    if isinstance(val, str):
        base = _TYPE_SPECS[val]
        return {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    return val


def _obj(props: Dict[str, Any], **extra: Any) -> Dict[str, Any]:
    return {"type": "object", **extra, "properties": {k: _spec(v) for k, v in props.items()}}


def _ref(name: str) -> Dict[str, Any]:
    return {"$ref": f"#/components/schemas/{name}"}


def _arr(items: Any, **extra: Any) -> Dict[str, Any]:
    return {"type": "array", **extra, "items": _spec(items)}


def _enum(*values: str) -> Dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def _any(**extra: Any) -> Dict[str, Any]:
    return {"type": "object", "additionalProperties": True, **extra}


def _page(ref_name: str, **extra: Any) -> Dict[str, Any]:
    return _obj({"items": _arr(_ref(ref_name)), "page": "i", "page_size": "i", "total": "i", **extra})


_CHAT_SESSION_PROPS: Dict[str, Any] = {
    "chat_id": "s", "title": "s", "user_id": "s", "message_count": "i",
    "pinned": "b", "favorite": "b", "metadata": "any", "created_at": "dt", "updated_at": "dt",
}
_SHARE_STATUS_SCHEMA = _obj({"share_id": "s", "status": "s"})
_DELETED_BOOL_SCHEMA = _obj({"deleted": "b"})
_ADMIN_IMPORT_SCHEMA = _obj({"created": "i", "updated": "i", "message": "s"})
_SSE_DESC = "SSE 流式响应；事件结构同 /v1/agents/responses（stream=true）"
_NULL_SCHEMA: Dict[str, Any] = {"type": "null"}


# ---------------------------------------------------------------------------
# 1. Component schema: reusable entity shapes
# ---------------------------------------------------------------------------

DATA_COMPONENTS: Dict[str, Dict[str, Any]] = {
    # ===== Chat =====
    "ChatSessionItem": _obj(_CHAT_SESSION_PROPS),
    "ChatMessageItem": _obj({
        "message_id": "s", "chat_id": "s", "role": _enum("user", "assistant"),
        "content": "s", "model": "s", "tool_calls": "arr", "metadata": "any", "created_at": "dt",
    }),
    "SearchChatResultItem": _obj({
        **_CHAT_SESSION_PROPS, "match_type": _enum("title", "content"), "matched_snippet": "s",
    }),
    # ===== Chat Shares =====
    "ShareMessageItem": _obj({
        "role": _enum("user", "assistant"), "content": "s", "is_markdown": "b",
        "created_at": "dt", "plan_data": "any",
        "tool_record": _obj(
            {"tool_calls": "any[]", "segments": "any[]"},
            description="Tool calls of this reply, when the share includes them.",
        ),
        "files": _arr(
            _obj({"file_id": "s", "name": "s", "mime_type": "s", "size": "i"}),
            description="Files a visitor may download via /v1/chat-shares/{share_id}/files/{file_id}.",
        ),
    }),
    "ShareRecordItem": _obj({
        "share_id": "s", "chat_id": "s", "origin_message_ts": "i", "title": "s",
        "preview_url": "s", "created_at": "dt", "expires_at": "dt",
        "expiry_option": _enum("3d", "15d", "3m", "permanent"),
        "created_by": "s", "created_by_username": "s",
        "status": _enum("valid", "expired"), "view_count": "i", "revoked": "b",
    }),
    "ChatSharePayload": _obj({
        "share_id": "s", "chat_id": "s", "origin_message_ts": "i", "title": "s",
        "items": _arr(_ref("ShareMessageItem")),
        "created_by": "s", "created_by_username": "s",
        "created_at": "dt", "expires_at": "dt", "expiry_option": "s",
    }),
    # ===== Admin Chat History =====
    "AdminChatSessionItem": _obj({
        "chat_id": "s", "user_id": "s", "username": "s", "title": "s",
        "message_count": "i", "created_at": "dt", "updated_at": "dt", "deleted_at": "dt",
    }),
    "AdminChatMessageItem": _obj({
        "message_id": "s", "role": "s", "content": "s", "model": "s",
        "tool_calls": "arr", "usage": "any", "error": "any", "created_at": "dt",
    }),
    "AdminUserItem": _obj({"user_id": "s", "username": "s"}),
    # ===== Knowledge Base =====
    "KBChunkPreview": _obj({
        "index": "i", "content": "s", "token_count": "i",
        "children_count": "i", "children_preview": "obj[]",
    }),
    "KBSpaceItem": _obj({
        "kb_id": "s", "name": "s", "description": "s",
        "document_count": "i", "created_at": "dt", "updated_at": "dt",
    }),
    "KBDocumentItem": _obj({
        "id": "s", "title": "s", "desc": "s", "filename": "s", "size": "i",
        "mime_type": "s", "storage_key": "s", "uploaded_at": "dt", "indexing_status": "s",
    }),
    "KBDocumentDetail": _obj({
        "id": "s", "title": "s", "desc": "s", "filename": "s",
        "mime_type": "s", "uploaded_at": "dt", "content": "s",
    }),
    "KBChunkItem": _obj({
        "chunk_id": "s", "document_id": "s", "chunk_index": "i",
        "content": "s", "tags": "s[]", "questions": "s[]",
    }),
    # ===== Agents =====
    "UserAgentItem": _obj({
        "agent_id": "s", "name": "s", "avatar": "s", "description": "s",
        "system_prompt": "s", "welcome_message": "s", "suggested_questions": "s[]",
        "mcp_server_ids": "s[]", "skill_ids": "s[]", "kb_ids": "s[]",
        "model_provider_id": "s", "temperature": "n", "max_tokens": "i",
        "max_iters": "i", "timeout": "i", "is_enabled": "b",
        "extra_config": "any", "created_at": "dt", "updated_at": "dt",
    }),
    "AvailableResources": _obj({"mcps": "any[]", "skills": "any[]", "kb": "any[]", "models": "any[]"}),
    # ===== Auth / User =====
    "UserAuthInfo": _obj({
        "user_id": "s", "username": "s", "email": "s", "avatar_url": "s",
        "nickname": "s", "real_name": "s", "department": "s", "expires_at": "dt",
        "sso_token": "s", "allowed_apps": "s[]", "lab_enabled": "b", "sites_enabled": "b",
        "can_use_voice": {"type": "boolean", "default": False},
        "can_use_evaluation": {"type": "boolean", "default": False},
    }),
    "CurrentUserInfo": _obj({
        "user_id": "s", "user_center_id": "s", "username": "s", "email": "s",
        "avatar": "s", "avatar_url": "s", "nickname": "s", "real_name": "s",
        "phone": "s", "department": "s", "auth_source": _enum("local", "external"),
        "can_change_password": "b", "created_at": "dt",
        "must_change_password": "b", "onboarding_required": "b", "teams": "any[]",
        "allowed_apps": {
            "type": "array", "items": {"type": "string"}, "nullable": True,
            "description": "null = 全部已启用应用可见；数组 = 仅列出的应用可见",
        },
        **{flag: "b" for flag in _CAPABILITY_FLAGS},
        # Per-file upload caps in MB; null = no cap.
        "my_space_upload_limit_mb": "ni", "personal_kb_upload_limit_mb": "ni",
        "my_space_quota_mb": "ni", "personal_kb_quota_mb": "ni",
    }),
    "UserPreferencesResponse": _obj({
        "default_model": "s", "language": "s", "theme": "s",
        "sidebar_layout": _enum("classic", "modern"),
        "enabled_skills": "s[]", "enabled_mcps": "s[]",
    }),
    # ===== Memories =====
    "MemorySettingsInfo": _obj({
        "memory_enabled": "b", "memory_write_enabled": "b", "mem0_available": "b",
        "reranker_enabled": "b", "reranker_available": "b",
    }),
    "MemoryFactItem": _obj({
        "id": "s", "content": "s", "layer": "s", "source": "s",
        "tags": "s[]", "confidentiality": "s", "ttl_days": "i", "evidence": "s",
    }),
    "ProfileMemoryInfo": _obj({
        "enabled": "b", "workspace_id": "s", "content_md": "s", "length": "i", "max_chars": "i",
    }),
    "MemoryAuditItem": _obj({
        "id": "s", "ts": "dt", "actor": "s", "action": "s", "layer": "s",
        "memory_id": "s", "workspace_id": "s", "chat_id": "s",
        "confidentiality": "s", "content_hash": "s", "reason": "s",
    }),
    "GraphMemoryInfo": _obj({"enabled": "b", "relations": "any[]", "count": "i"}),
    # ===== Catalog =====
    "CatalogItemBase": _obj({
        "id": "s", "name": "s", "description": "s", "enabled": "b", "config": "any", "metadata": "any",
    }),
    "KBCatalogItem": _obj({
        "id": "s", "kind": _enum("knowledge_base"), "name": "s", "description": "s",
        "enabled": "b", "version": "s", "provider": "s",
        "visibility": _enum("public", "private"), "is_public": "b", "chunk_method": "s",
        "document_count": "i", "total_size_bytes": "i", "detail": "s", "tags": "s[]",
        "system_managed": "b", "pinned": "b", "editable": "b", "deletable": "b", "uploadable": "b",
    }),
    "CatalogData": _obj({
        "skills": _arr(_ref("CatalogItemBase")), "agents": _arr(_ref("CatalogItemBase")),
        "mcp": _arr(_ref("CatalogItemBase")), "kb": _arr(_ref("KBCatalogItem")),
    }),
}


# ---------------------------------------------------------------------------
# 2. Endpoint registry: (METHOD, PATH) → data field schema
# ---------------------------------------------------------------------------

DATA_SCHEMAS: Dict[Tuple[str, str], Dict[str, Any]] = {
    # ===== Chat =====
    ("GET", "/v1/chats"): _page("ChatSessionItem"),
    ("POST", "/v1/chats"): _ref("ChatSessionItem"),
    ("GET", "/v1/chats/search"): _obj({"items": _arr(_ref("SearchChatResultItem")), "total": "i"}),
    ("GET", "/v1/chats/{chat_id}"): _ref("ChatSessionItem"),
    ("PATCH", "/v1/chats/{chat_id}"): _ref("ChatSessionItem"),
    ("DELETE", "/v1/chats/{chat_id}"): _NULL_SCHEMA,
    ("GET", "/v1/chats/{chat_id}/messages"): _page("ChatMessageItem"),
    ("GET", "/v1/chats/{chat_id}/messages/{message_id}/followups"): _obj({"follow_up_questions": "s[]"}),
    ("POST", "/v1/agents/responses"): _obj({
        "chat_id": "s", "response": "s", "timestamp": "dt", "is_markdown": "b",
        "route": "s", "sources": "any[]", "artifacts": "any[]", "warnings": "s[]",
    }),
    ("POST", "/v1/chats/{chat_id}/regenerate"): _any(description=_SSE_DESC),
    ("POST", "/v1/chats/{chat_id}/edit"): _any(description=_SSE_DESC),
    ("GET", "/v1/chats/{chat_id}/feedback"): _obj({
        "gate_enabled": {
            "type": "boolean",
            "description": "本次响应所用的评价判定开关状态；为 false 时 not_needed / gating 恒为空",
        },
        "items": {
            "type": "object",
            "description": "当前用户对各条回答的评价，按 message_id 索引",
            "additionalProperties": {"type": "object", "additionalProperties": True},
        },
        "excluded": {
            "type": "array", "items": {"type": "string"},
            "description": "定时任务 / 循环任务的回答（不参与评价）",
        },
        "not_needed": {
            "type": "array", "items": {"type": "string"},
            "description": "评价判定为无需评价的回答（不显示评价卡，仍可主动评价）；判定关闭时为空",
        },
        "gating": {
            "type": "array", "items": {"type": "string"},
            "description": "刚交付、评价判定结果还没出来的回答；判定关闭时为空",
        },
    }),
    ("POST", "/v1/chats/messages/{message_id}/feedback"): _obj({
        "ok": "b", "feedback_id": "s", "rating": _enum("like", "dislike"),
        "verdict": _enum("adopt", "revise", "reject"), "reasons": "s[]",
    }),
    # ===== Chat Shares =====
    ("POST", "/v1/chat-shares"): _obj({
        "share_id": "s", "preview_url": "s", "expires_at": "dt", "expiry_option": "s",
    }),
    ("GET", "/v1/chat-shares"): _obj({"items": _arr(_ref("ShareRecordItem"))}),
    ("GET", "/v1/chat-shares/{share_id}"): _ref("ChatSharePayload"),
    ("POST", "/v1/chat-shares/{share_id}/revoke"): _SHARE_STATUS_SCHEMA,
    ("POST", "/v1/chat-shares/{share_id}/restore"): _SHARE_STATUS_SCHEMA,
    # ===== Admin Chat History =====
    ("GET", "/v1/admin/chat-history/sessions"): _page("AdminChatSessionItem"),
    ("GET", "/v1/admin/chat-history/sessions/{chat_id}/messages"): _arr(_ref("AdminChatMessageItem")),
    ("GET", "/v1/admin/chat-history/users"): _arr(_ref("AdminUserItem")),
    # ===== Knowledge Base =====
    ("POST", "/v1/catalog/kb/preview-chunks"): _obj({
        "total_chunks": "i", "total_children": "i", "chunks": _arr(_ref("KBChunkPreview")),
    }),
    ("POST", "/v1/catalog/kb"): _ref("KBSpaceItem"),
    ("POST", "/v1/catalog/kb/polish-description"): _obj({"description": "s"}),
    ("PATCH", "/v1/catalog/kb/{kb_id}"): _ref("KBSpaceItem"),
    ("DELETE", "/v1/catalog/kb/{kb_id}"): _NULL_SCHEMA,
    ("POST", "/v1/catalog/kb/{kb_id}/documents"): _obj({
        "document_id": "s", "kb_id": "s", "title": "s", "filename": "s",
        "size_bytes": "i", "mime_type": "s", "storage_key": "s", "checksum": "s", "indexing_status": "s",
    }),
    ("GET", "/v1/catalog/kb/{kb_id}/documents"): _page(
        "KBDocumentItem",
        status_counts=_obj({"indexed": "i", "processing": "i", "failed": "i"}),
    ),
    ("GET", "/v1/catalog/kb/{kb_id}/documents/{document_id}"): _ref("KBDocumentDetail"),
    ("DELETE", "/v1/catalog/kb/{kb_id}/documents/{document_id}"): _NULL_SCHEMA,
    ("POST", "/v1/catalog/kb/{kb_id}/documents/{document_id}/reindex"): _obj({
        "document_id": "s", "indexing_status": "s",
    }),
    ("GET", "/v1/catalog/kb/{kb_id}/chunks"): _page("KBChunkItem"),
    ("PATCH", "/v1/catalog/kb/{kb_id}/chunks/{chunk_id}"): _obj({
        "chunk_id": "s", "tags": "s[]", "questions": "s[]",
    }),
    # ===== Agents =====
    ("GET", "/v1/agents"): _arr(_ref("UserAgentItem")),
    ("GET", "/v1/agents/available-resources"): _ref("AvailableResources"),
    ("GET", "/v1/agents/{agent_id}"): _ref("UserAgentItem"),
    ("POST", "/v1/agents"): _ref("UserAgentItem"),
    ("POST", "/v1/agents/import"): _obj({"created": "i", "agents": _arr(_ref("UserAgentItem"))}),
    ("PUT", "/v1/agents/{agent_id}"): _ref("UserAgentItem"),
    ("DELETE", "/v1/agents/{agent_id}"): _DELETED_BOOL_SCHEMA,
    # ===== Admin Agents =====
    ("GET", "/v1/admin/agents"): _arr(_ref("UserAgentItem")),
    ("POST", "/v1/admin/agents"): _ref("UserAgentItem"),
    ("POST", "/v1/admin/agents/import"): _ADMIN_IMPORT_SCHEMA,
    ("POST", "/v1/admin/agents/import-file"): _ADMIN_IMPORT_SCHEMA,
    ("GET", "/v1/admin/agents/{agent_id}"): _ref("UserAgentItem"),
    ("PUT", "/v1/admin/agents/{agent_id}"): _ref("UserAgentItem"),
    ("PUT", "/v1/admin/agents/{agent_id}/toggle"): _ref("UserAgentItem"),
    ("DELETE", "/v1/admin/agents/{agent_id}"): _DELETED_BOOL_SCHEMA,
    # ===== Auth =====
    ("POST", "/v1/auth/ticket/exchange"): _ref("UserAuthInfo"),
    ("GET", "/v1/auth/session/check"): _ref("UserAuthInfo"),
    ("POST", "/v1/auth/logout"): _obj({"login_url": "s"}),
    # ===== Current user =====
    ("GET", "/v1/me"): _ref("CurrentUserInfo"),
    ("PATCH", "/v1/me"): _ref("CurrentUserInfo"),
    # ===== User preferences =====
    ("GET", "/v1/users/{user_id}/preferences"): _ref("UserPreferencesResponse"),
    ("PUT", "/v1/users/{user_id}/preferences"): _NULL_SCHEMA,
    # ===== Memories =====
    ("GET", "/v1/memories/settings"): _ref("MemorySettingsInfo"),
    ("PATCH", "/v1/memories/settings"): _any(
        description="返回 MemorySettingsInfo 的子集（仅包含本次更新的字段）"
    ),
    ("GET", "/v1/memories"): _obj({"enabled": "b", "items": _arr(_ref("MemoryFactItem")), "count": "i"}),
    ("DELETE", "/v1/memories"): _obj({"message": "s"}),
    ("DELETE", "/v1/memories/{memory_id}"): _obj({"deleted": "s"}),
    ("GET", "/v1/memories/profile"): _ref("ProfileMemoryInfo"),
    ("GET", "/v1/memories/audit"): _obj({"enabled": "b", "items": _arr(_ref("MemoryAuditItem")), "count": "i"}),
    ("GET", "/v1/memories/graph"): _ref("GraphMemoryInfo"),
    # ===== Catalog =====
    ("GET", "/v1/catalog"): _ref("CatalogData"),
    ("PATCH", "/v1/catalog/{kind}/{id}"): _obj({"kind": "s", "id": "s", "enabled": "b", "config": "any"}),
}
