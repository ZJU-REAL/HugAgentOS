"""Shared prompt-assembly constants.

Owner module for ``prompts``. Imports only the standard library.
"""

from __future__ import annotations

# ── 取值词表 ────────────────────────────────────────────────────────

# part_id / display name of the project-mode section in AdminPromptPart; editable/versionable in
# the Config console, appended only to project chats (project_section, prompt_runtime, system_builder).
PROJECT_MODE_PART_ID = "project_mode"
PROJECT_MODE_DISPLAY_NAME = "项目模式段（动态附加）"

# Prompt parts skipped per capability kind (desktop_workspace; api prompt_management, core/agent/prompt_pool/rendering).
SKIP_PARTS = {
    "code_exec": {"system/00_sandbox_environment", "system/10_tools_and_capabilities"},
}

# Placeholder for the current time in cached prompt templates; system_builder substitutes it per request.
PROMPT_NOW_SENTINEL = "__PROMPT_NOW_PLACEHOLDER__"
# Context keys that identify the conversation, not the prompt: whatever of them a prompt shows is
# rendered into ``desktop_environment`` first, so they never join the cache key (system_builder).
SESSION_ONLY_CTX_KEYS = ("chat_id", "sandbox_session_id")


# ── 限制与超时 ───────────────────────────────────────────────────────

# System prompt TTL cache lifetime in seconds (prompt_runtime cache, system_builder).
PROMPT_CACHE_TTL_S = 300.0
