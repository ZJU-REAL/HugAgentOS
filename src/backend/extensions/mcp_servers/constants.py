"""Constants shared by the MCP server packages under ``extensions.mcp_servers``.

Stdlib-only leaf module: MCP processes import it without pulling in backend code.
"""

from __future__ import annotations

# ── Vocabularies ────────────────────────────────────────────────────────────
# Runtime headers the backend injects into every MCP request (wire contract with
# core/agent/assembly/tools/mcp_config.py and core/agent/api_access/scope.py; values
# must not change). Read via ``_context.header`` by every server package.

# Calling user id; _context.current_user, site_publish, retrieve_dataset_content, browser_runtime.
HDR_USER = "x-current-user-id"
# Chat id of the calling run; site_publish, browser_runtime, desktop gateway forwarding.
HDR_CHAT = "x-chat-id"
# Conversation id (chat id fallback / channel conversation); site_publish, automation_task,
# browser_runtime.
HDR_CONV = "x-conversation-id"
# Channel id of a channel run (deliver_to="here"); automation_task, desktop gateway forwarding.
HDR_CHANNEL = "x-channel-id"
# Comma-separated external dataset ids the run may read; retrieve_dataset_content.
HDR_ALLOWED_DATASET_IDS = "x-allowed-dataset-ids"
# Comma-separated local KB ids the run may read; retrieve_dataset_content.
HDR_ALLOWED_KB_IDS = "x-allowed-kb-ids"
# "true"/"false": whether retrieval reranks; retrieve_dataset_content, desktop gateway forwarding.
HDR_RERANKER_ENABLED = "x-reranker-enabled"
# Encrypted data source id choosing the database; database_mcp (set by datasources/market.py).
HDR_DATASOURCE_ID = "x-datasource-id"

# Other vocabularies

# MCP tool annotations of read-only industry tools.
# Used by ai_chain_information_mcp/industry_tools.py, ai_chain_information_mcp/research_tools.py.
READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}

# Search provider -> API key setting name. Used by internet_search_mcp/impl.py.
KEY_NAMES = {
    "baidu": "BAIDU_API_KEY",
    "deepseek": "DEEPSEEK_SEARCH_API_KEY",
    "langsearch": "LANGSEARCH_API_KEY",
    "tavily": "TAVILY_API_KEY",
}

# space_files read tool name (tool contract).
# Used by space_files_mcp/permissions.py, space_files_mcp/server.py.
READ_TOOL = "space_files_read"

# space_files write tool name (tool contract).
# Used by space_files_mcp/permissions.py, space_files_mcp/server.py.
WRITE_TOOL = "space_files_write"


# ── Limits and timeouts ─────────────────────────────────────────────────────

# Concurrent provider requests per search process.
# Used by internet_search_mcp/impl.py, internet_search_mcp/server.py.
MAX_INFLIGHT = 8

# Characters of one industry upstream response a tool result may hold.
# Used by ai_chain_information_mcp/client.py, ai_chain_information_mcp/normalize.py.
INDUSTRY_RESPONSE_MAX_CHARS = 25_000


# ── Paths and file names ────────────────────────────────────────────────────

# Baidu Qianfan web search endpoint.
# Used by core/foundation/infra/probes/service_probes.py, internet_search_mcp/providers.py.
BAIDU_SEARCH_URL = "https://qianfan.baidubce.com/v2/ai_search/web_search"

# LangSearch web search endpoint.
# Used by core/foundation/infra/probes/service_probes.py, internet_search_mcp/providers.py.
LANGSEARCH_SEARCH_URL = "https://api.langsearch.com/v1/web-search"

# Tavily search endpoint.
# Used by core/foundation/infra/probes/service_probes.py, internet_search_mcp/providers.py.
TAVILY_SEARCH_URL = "https://api.tavily.com/search"

# DeepSeek search endpoint.
# Used by core/foundation/infra/probes/service_probes.py, internet_search_mcp/providers.py.
DEEPSEEK_SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
