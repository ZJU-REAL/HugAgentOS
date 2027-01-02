"""Constants shared across the desktop feature (bridge, capabilities, observability)."""

from __future__ import annotations

from extensions.mcp_servers.constants import (
    HDR_ALLOWED_DATASET_IDS, HDR_CHANNEL, HDR_CHAT, HDR_CONV, HDR_RERANKER_ENABLED,
)

# ── Vocabularies ────────────────────────────────────────────────────────────

# MCP runtime headers a desktop gateway tool call may forward. Used by api/capability_tools.py.
RUNTIME_CONTEXT_HEADERS = {HDR_CHAT, HDR_CHANNEL, HDR_CONV, HDR_ALLOWED_DATASET_IDS, HDR_RERANKER_ENABLED}

# Conversation log status covering pending and running runs together.
# Used by observability/managed_runs.py, api/routes/v1/admin_usage_logs.py.
RUN_STATUS_ACTIVE = "active"

# Env var holding the desktop bridge shared secret. Used by auth/bridge.py, capability/service.py.
BRIDGE_SECRET_ENV = "HUGAGENT_DESKTOP_BRIDGE_SECRET"

# ContentBlock id of the cloud bridge state. Used by bridge/identity.py.
BRIDGE_BLOCK_ID = "desktop_cloud_bridge"

# Manifest cache entry kind for tool lists. Used by bridge/client.py, bridge/manifest_cache.py.
KIND_TOOLS = "tools"

# Agent fields stored in a local agent JSON.
# Used by capabilities/agents.py, capabilities/runtime/connectors.py.
AGENT_JSON_FIELDS = (
    "agent_id",
    "owner_type",
    "name",
    "avatar",
    "description",
    "welcome_message",
    "suggested_questions",
    "mcp_server_ids",
    "skill_ids",
    "plugin_ids",
    "kb_ids",
    "model_provider_id",
    "temperature",
    "max_tokens",
    "max_iters",
    "timeout",
    "is_enabled",
    "sort_order",
    "source_market_slug",
    "ontology_tags",
    "version",
    "extra_config",
    "dependencies",
    "platforms",
    "extensions",
)

# Profile of locally configured JSON MCP connectors.
# Used by bridge/gateway.py, capabilities/connectors.py, capabilities/management_context.py.
MCP_JSON_PROFILE = "local-json"

# Capability source: synced from the cloud.
# Used by capabilities/agents.py, capabilities/connectors.py, capabilities/skills.py.
SOURCE_CLOUD = "cloud"

# Capability source: created on this device.
# Used by capabilities/agents.py, capabilities/connectors.py, capabilities/plugins.py +2 more.
SOURCE_LOCAL = "local"

# Capability source: shipped with the app.
# Used by capabilities/skill_candidates.py, capabilities/skills.py.
SOURCE_BUILTIN = "builtin"

# Capability source: contributed by a plugin. Used by capabilities/skill_publication.py.
SOURCE_PLUGIN = "plugin"

# Key prefix of desktop capability run records (persisted).
# Used by capabilities/runtime/connectors.py, capabilities/runtime/state.py.
CAPABILITY_RUN_PREFIX = "desktop_capability_run:"

# Request header naming the desktop device. Used by api/capability_dependencies.py.
CAPABILITY_DEVICE_HEADER = "x-desktop-device-id"

# Used by observability/projection.py, observability/sync.py.
# Only these business fields may leave a desktop. Never serialize ORM relationships or full metadata.
FIELDS = {
    "session": "chat_id title message_count created_at updated_at deleted_at",
    "message": "message_id chat_id chat_seq role content model tool_calls usage error created_at",
    "run": "run_id chat_id message_id status created_at updated_at started_at completed_at error_message usage agent_id agent_name",
    "tool": "id trace_id chat_id message_id tool_name tool_display_name tool_call_id mcp_server tool_args tool_result status source duration_ms error_message subagent_log_id skill_log_id started_at created_at effect_id",
    "skill": "id trace_id chat_id message_id skill_id skill_name skill_version skill_source invocation_type script_name script_language script_args script_stdout script_stderr output_truncated exit_code status source duration_ms error_message subagent_log_id started_at created_at",
    "agent": "id trace_id chat_id message_id subagent_id subagent_name subagent_type model input_messages output_content token_usage tool_calls_count skill_calls_count status error_message duration_ms parent_subagent_log_id started_at completed_at created_at",
    "usage": "chat_id attempt_id run_id kind operation_name provider model effect_id prompt_tokens completion_tokens cache_read_tokens cache_write_tokens latency_ms status retry_of attempt_seq created_at",
    "model": "chat_id run_id message_id attempt_id provider model status duration_ms usage error created_at",
}

# ── Limits and timeouts ─────────────────────────────────────────────────────

# Desktop login poll interval (s) told to the client.
# Used by api/desktop_login.py, auth/login_store.py.
POLL_INTERVAL = 2

# First retry delay after a failed manifest sync (s). Used by bridge/client.py.
MANIFEST_NEG_TTL_S = 30.0

# Upper bound of the manifest retry back-off (s). Used by bridge/client.py.
MANIFEST_NEG_TTL_MAX_S = 600.0

# Used by capability/configs.py, capability/manifest_cache.py.
# 网关每次工具调用都要做归属校验；底层 get_owned_servers 不带缓存（防跨用户
# 泄漏的设计），这里按用户加同节奏的 30s TTL，命中后校验退化为纯内存查找。
EFFECTIVE_CONFIG_TTL_S = 30.0

# Maximum observability sync batch size (bytes).
# Used by api/desktop_observability.py, observability/projection.py.
MAX_BATCH_BYTES = 2 * 1024 * 1024
