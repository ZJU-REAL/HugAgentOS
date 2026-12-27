"""LLM runtime vocabulary, limits and patterns shared across modules.

Owner module for constants shared by ``core/llm`` and its consumers
(``core/agent_runtime``, ``core/chat``, ``core/sandbox``, ``core/jobs``,
``orchestration``, ``personal_agent``, ``features``). Only the standard
library may be imported here.

Context kinds, policies and the metadata key are written into chat message
metadata and read back on replay; header names cross the process boundary to
MCP servers; environment variable names are documented settings. None of their
values may change.

Consumers that tests monkeypatch read through the module
(``llm_constants.X``); the rest import names directly.
"""
from __future__ import annotations

import os
import re

# ── 取值词表 ─────────────────────────────────────────────────────────────

# Version tag of the context IR stored on items (llm/context/ir).
CONTEXT_SCHEMA_VERSION = "harness.context.v2"

# Message-metadata key holding a context item's IR fields; written by context
# producers (agent_runtime, chat, sandbox commands, orchestration plans,
# personal_agent worker) and read by llm/context and llm/runtime.
SESSION_CONTEXT_META_KEY = "_context_item"

# AgentScope ``Msg.metadata`` key carrying the context items a message was
# rendered from (llm/context/adapter writes and reads it; llm/runtime
# message_compat writes it when replaying history). In-memory only.
CONTEXT_META_KEY = "harness_context_items"

# Context item kinds (persisted in message metadata; llm/context/*, usage
# accounting, agent_runtime, chat, sandbox, jobs, orchestration, personal_agent).
KIND_SYSTEM_RULE = "system_rule"
KIND_USER_INPUT = "user_input"
KIND_ASSISTANT = "assistant_history"
KIND_MEMORY = "memory"
KIND_IDENTITY = "identity"
KIND_PROJECT = "project_material"
KIND_THINKING = "thinking"
KIND_TOOL_CALL = "tool_call"
KIND_TOOL_RESULT = "tool_result"
KIND_REMINDER = "reminder"
KIND_COMPACTION = "compaction_summary"
KIND_ATTACHMENT = "attachment"

# Truncation policies of a context item (llm/context, agent_runtime, chat,
# sandbox commands, orchestration plans, personal_agent worker).
POLICY_NEVER = "never"
POLICY_DROP = "drop"
POLICY_HEAD_TAIL = "head_tail"
POLICY_TAIL = "tail"

# Who sees a context item: the model, or only the request manifest
# (llm/context/ir, adapter, items, provider/reference conversion, usage).
VISIBILITY_MODEL = "model"
VISIBILITY_MANIFEST_ONLY = "manifest_only"

# Tool-result metadata naming who stopped the call, and the value for a call a user
# steer stopped: that run goes on, unlike one whose tool was cancelled with it
# (chat/steer_hook and llm/runtime/tool_interrupt write it; llm/runtime
# manifest_agent and stream_events read it).
INTERRUPTED_BY_META_KEY = "interrupted_by"
INTERRUPTED_BY_STEER = "user_steer"

# Kinds counted as tool traffic (llm/context/ir, llm/context/usage).
TOOL_KINDS = {KIND_TOOL_CALL, KIND_TOOL_RESULT}

# Kinds that make up one model step (llm/context/ir, adapter).
STEP_KINDS = frozenset({KIND_ASSISTANT, KIND_THINKING, KIND_TOOL_CALL, KIND_TOOL_RESULT})

# Kinds that belong to the conversation proper (llm/context/ir).
CONVERSATION_KINDS = STEP_KINDS | {KIND_USER_INPUT}

# Content block types whose output may be pruned to fit the budget (llm/context/content).
TRUNCATABLE_BLOCK_TYPES = {"tool_result"}

# The only tool_result fields a provider formatter sends. Everything else on
# the block (metadata, state, timestamps) never reaches the model, so it must
# never spend the model's context budget either (llm/context/content).
TOOL_RESULT_MODEL_FIELDS = ("type", "id", "name", "output")

# Placeholder left where tool output was pruned (llm/context/content).
PRUNED_OUTPUT_TEMPLATE = "[tool output pruned to fit the context budget: {tokens} tokens omitted]"

# Schema tag of context-usage snapshots; the frontend mirrors it in
# src/frontend/src/utils/contextUsageSnapshot.ts (llm/context/usage, budget,
# chat/compaction/usage_projection).
CONTEXT_USAGE_SCHEMA_VERSION = "context-usage.v2"

# Failure causes of a side model call (llm/runtime/one_shot ModelOutcome.error);
# also written into intent-router and evaluation-gate results
# (chat/mode_router, chat/evaluation_gate, agent_runtime).
CAUSE_TIMEOUT = "timeout"
CAUSE_MODEL_ERROR = "model_error"
CAUSE_TOOL_CALL = "tool_call"
# The side call answered but its JSON could not be parsed
# (chat/mode_route_decision, chat/evaluation_gate).
CAUSE_PARSE_ERROR = "parse_error"

# Tools whose result carries the resolved checklist (``metadata["plan"]``);
# they never get a tool card (llm/tools/plan_update, llm/context/workspace_hooks,
# agent_runtime streams, features/task_monitor/trace).
PLAN_TOOLS = ("update_plan", "wrap_up")

# Tuple kind of sub-agent events on the stream loop's event queue, next to
# "ev"/"err"/"done" (llm/subagents/stream, llm/runtime/stream_loop).
SUBAGENT_QUEUE_KIND = "subagent"

# Tools whose file_id results never earn a pin hint (llm/context/workspace_hooks).
PIN_HINT_SKIP_TOOLS: frozenset[str] = frozenset(
    {
        "pin_to_workspace",  # the pin tool itself
        "read_artifact",  # echoes the input file_id; reading, not producing
        "generate_response",  # the ReActAgent finish function
    }
)

# Result fields that may hold a citable item list (llm/citations/extraction).
CITATION_LIST_FIELD_ALIASES: tuple[str, ...] = (
    "items",
    "results",
    "events",
    "pages",
    "records",
    "entries",
    "data",
    "list",
    "rows",
    "docs",
)

# Tools whose results never get citation anchors (llm/citations/anchor, hook).
CITATION_SKIP_TOOLS = frozenset(
    {
        # 自研文件/沙盒操作
        "Write",
        "Edit",
        "Bash",
        "write_stdin",
        "sandbox_put_artifact",
        "sandbox_get_artifact",
        "pin_to_workspace",
        "channel_read_attachment",
        "choose_design",
        "ask_user_question",
        "view_text_file",
        "load_skill",
        "Glob",
        "Grep",
        # 产物/发布/批量
        "publish_site",
        # 定时任务写操作
        "create_scheduled_task",
        "update_scheduled_task",
        "pause_scheduled_task",
        "resume_scheduled_task",
        "delete_scheduled_task",
        "list_scheduled_tasks",
        "list_channel_conversations",
        "get_scheduled_task",
        "list_task_history",
        # 技能管理
        "search_marketplace",
        "list_my_skills",
        "install_from_marketplace",
        "register_skill",
        "submit_to_marketplace",
        "delete_skill",
        "edit_skill",
        # 能力/资产发现
        "list_datasets",
        # 子智能体的引用由其内部工具的嵌套事件承载
        "call_subagent",
    }
)

# Request header carrying the signed invocation proof to built-in MCP servers
# (llm/mcp/invocation, llm/mcp/client, features/desktop/capability/mcp).
MCP_INVOCATION_HEADER = "X-Hugagent-Invocation"

# Request header naming the plugin that issued an MCP call
# (llm/mcp/invocation, client, factory/tools/mcp_config, features/desktop/capability/mcp).
MCP_PLUGIN_HEADER = "X-Hugagent-Plugin-Id"

# MCP configs whose tools come from a stored manifest, with no live session
# (llm/mcp/lifetime, llm/mcp/discovery, factory/tools/mcp_connections).
MCP_MANIFEST_SOURCES = frozenset({"cloud_manifest", "plugin_manifest"})

# System-prompt section id of the MCP server guidance (llm/mcp/server_guidance,
# llm/factory/assembly).
MCP_SERVER_GUIDANCE_SECTION_ID = "runtime/mcp_servers"

# Id of the built-in prompt version in the prompt pool (persisted;
# llm/prompt_files, llm/prompt_versions). core/db/prompt_pool_upgrade.py keeps a
# deliberately frozen copy.
DEFAULT_PROMPT_VERSION_ID = "default"

# ── 限制与超时 ───────────────────────────────────────────────────────────

# Spacing of context item sequence numbers (llm/context/adapter, provider
# conversion, rendering).
CONTEXT_SEQUENCE_STRIDE = 1_000

# Per-turn read_artifact budget per file (llm/tools/read_artifact_tool).
MAX_FILE_CONTENT_CHARS = 50_000

# Minimum spacing of model-progress events (llm/runtime/stream_loop).
MODEL_PROGRESS_MIN_INTERVAL_S = 5.0

# Poll interval of the stream loop's event queue (llm/runtime/stream_loop).
QUEUE_POLL_INTERVAL_S = 3.0

# Sub-agents running at once on one event loop, across every chat and user;
# further call_subagent dispatches wait their turn (llm/subagents/tool).
SUBAGENT_MAX_CONCURRENT = 16

# Streaming deltas (answer text, thinking, tool arguments) are merged by
# ``delta_coalescer`` into at most one event per interval, or sooner once this
# many characters wait (llm/runtime/delta_coalescer).
DELTA_FLUSH_INTERVAL_S = 0.05
DELTA_FLUSH_CHARS = 256

# Longest a tool may stay suspended on a human decision (confirmations,
# questions). ChatRun and its Redis event stream outlive it, so infrastructure
# cannot expire before a legitimate user wait does
# (llm/tools/confirmation, llm/tools/user_questions).
HUMAN_INTERACTION_MAX_WAIT_SECONDS = max(
    1,
    int(os.getenv("HUMAN_INTERACTION_MAX_WAIT_SECONDS", "7200")),
)
# Extra time a run's event stream is kept after the longest wait, for recovery.
HUMAN_INTERACTION_STREAM_RECOVERY_GRACE_SECONDS = max(
    60,
    int(os.getenv("HUMAN_INTERACTION_STREAM_RECOVERY_GRACE_SECONDS", "1800")),
)
# TTL of a run's event stream and of sub-agent sessions
# (runs/events/writer, llm/subagents/sessions).
HUMAN_INTERACTION_STREAM_TTL_SECONDS = (
    HUMAN_INTERACTION_MAX_WAIT_SECONDS + HUMAN_INTERACTION_STREAM_RECOVERY_GRACE_SECONDS
)

# Idle time after which per-chat confirmation and question state with nothing
# pending is dropped (llm/tools/confirmation/state, shared; llm/tools/user_questions).
HUMAN_INTERACTION_IDLE_TTL_S = 1800

# Most questions one ask_user_question request may hold; the model request and
# the browser answer share this cap (llm/tools/user_questions, llm/mcp/callbacks,
# chat/operations/schemas).
MAX_USER_QUESTIONS = 8

# Rough size of one attachment handle block, reported to the frontend so its
# context gauge estimates what the backend actually injects for a staged file
# (llm/runtime/file_context, api/routes/v1/models).
ATTACHMENT_HANDLE_EST_CHARS = 300

# Citation title and snippet limits (llm/citations/extraction, anchor).
CITATION_TITLE_MAX = 120
CITATION_SNIPPET_MAX = 3000
CITATION_WHOLE_SNIPPET_MAX = 500

# ── 正则 ─────────────────────────────────────────────────────────────────

# A "file_id" field in a tool result (llm/context/workspace_hooks).
FILE_ID_RE = re.compile(r'"file_id"\s*:\s*"([A-Za-z0-9_\-]+)"')

# An HTTP 4xx/5xx status in a model error text (llm/runtime/stream_text). Every
# match starts with HTTP_ERR_PREFIX, case-sensitively: the caller finds that
# literal first and runs the regex only from there.
HTTP_ERR_PREFIX = "HTTP"
HTTP_ERR_RE = re.compile(re.escape(HTTP_ERR_PREFIX) + r"\s*[45]\d\d")

# A citation anchor id such as "e12" (llm/citations/allocator).
CITATION_ANCHOR_RE = re.compile(r"^e(\d+)$")
