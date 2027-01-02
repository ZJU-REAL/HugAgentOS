"""Agent vocabulary, limits and patterns shared across modules.

Owner module for constants shared by ``core/agent`` and its consumers
(``core/agent/turn``, ``core/chat``, ``core/workspace/sandbox``, ``core/jobs``,
``orchestration``, ``personal_agent``, ``features``). Only the standard
library may be imported here.

Context kinds, policies and the metadata key are written into chat message
metadata and read back on replay; header names cross the process boundary to
MCP servers; environment variable names are documented settings. None of their
values may change.

Paths in the comments are relative to ``core/agent`` unless they name another package.
Consumers that tests monkeypatch read through the module (``llm_constants.X``); the rest
import names directly.
"""
from __future__ import annotations

import os
import re

# ── 取值词表 ─────────────────────────────────────────────────────────────

# Version tag of the context IR stored on items (context/assembler).
CONTEXT_SCHEMA_VERSION = "harness.context.v2"

# Message-metadata key holding a context item's IR fields; written by context
# producers (turn, chat, sandbox commands, orchestration plans, personal_agent
# worker) and read by context/messages.
SESSION_CONTEXT_META_KEY = "_context_item"

# AgentScope ``Msg.metadata`` key carrying the context items a message was
# rendered from (context/messages/adapter writes and reads it; its history
# module writes it when replaying stored rows). In-memory only.
CONTEXT_META_KEY = "harness_context_items"

# Who sees a context item: the model, or only the request manifest
# (context/assembler, items, messages, budget/usage).
VISIBILITY_MODEL = "model"
VISIBILITY_MANIFEST_ONLY = "manifest_only"

# Tool-result metadata naming who stopped the call, and the value for a call a user
# steer stopped: that run goes on, unlike one whose tool was cancelled with it
# (chat/steering/hook and loop/hooks write it; loop/manifest_agent and
# loop/streaming/stream_events read it).
INTERRUPTED_BY_META_KEY = "interrupted_by"
INTERRUPTED_BY_STEER = "user_steer"

# Content block types whose output may be pruned to fit the budget (context/content).
TRUNCATABLE_BLOCK_TYPES = {"tool_result"}

# The only tool_result fields a provider formatter sends. Everything else on
# the block (metadata, state, timestamps) never reaches the model, so it must
# never spend the model's context budget either (context/content).
TOOL_RESULT_MODEL_FIELDS = ("type", "id", "name", "output")

# Placeholder left where tool output was pruned (context/content).
PRUNED_OUTPUT_TEMPLATE = "[tool output pruned to fit the context budget: {tokens} tokens omitted]"

# Schema tag of context-usage snapshots; the frontend mirrors it in
# src/frontend/src/utils/contextUsageSnapshot.ts (context/budget,
# chat/compaction/usage_projection).
CONTEXT_USAGE_SCHEMA_VERSION = "context-usage.v2"

# Failure causes of a side model call (one_shot.ModelOutcome.error);
# also written into intent-router and evaluation-gate results
# (chat/modes/router, chat/evaluation/gate, turn).
CAUSE_TIMEOUT = "timeout"
CAUSE_MODEL_ERROR = "model_error"
CAUSE_TOOL_CALL = "tool_call"
# The side call answered but its JSON could not be parsed
# (chat/modes/route_decision, chat/evaluation/gate).
CAUSE_PARSE_ERROR = "parse_error"

# Tools whose result carries the resolved checklist (``metadata["plan"]``);
# they never get a tool card (tools/plan_update, context/additions/workspace_hooks,
# turn/streaming, features/task_monitor/trace).
PLAN_TOOLS = ("update_plan", "wrap_up")

# Tuple kind of sub-agent events on the stream loop's event queue, next to
# "ev"/"err"/"done" (subagents/stream, loop/streaming/stream_loop).
SUBAGENT_QUEUE_KIND = "subagent"

# Tools whose file_id results never earn a pin hint (context/additions/workspace_hooks).
PIN_HINT_SKIP_TOOLS: frozenset[str] = frozenset(
    {
        "pin_to_workspace",  # the pin tool itself
        "read_artifact",  # echoes the input file_id; reading, not producing
        "generate_response",  # the ReActAgent finish function
    }
)

# Result fields that may hold a citable item list (citations/extraction).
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

# Tools whose results never get citation anchors (citations/anchor, hook).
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


# MCP configs whose tools come from a stored manifest, with no live session
# (mcp/lifetime, mcp/discovery, assembly/tools/mcp_connections).
MCP_MANIFEST_SOURCES = frozenset({"cloud_manifest", "plugin_manifest"})

# System-prompt section id of the MCP server guidance (mcp/server_guidance,
# assembly/prompts).
MCP_SERVER_GUIDANCE_SECTION_ID = "runtime/mcp_servers"

# Id of the built-in prompt version in the prompt pool (persisted;
# prompt_pool/files, prompt_pool/versions). core/foundation/db/upgrades/prompt_pool_upgrade.py keeps a
# deliberately frozen copy.
DEFAULT_PROMPT_VERSION_ID = "default"

# ── 限制与超时 ───────────────────────────────────────────────────────────

# Spacing of context item sequence numbers (context/messages).
CONTEXT_SEQUENCE_STRIDE = 1_000

# Per-turn read_artifact budget per file (tools/reading/read_artifact_tool).
MAX_FILE_CONTENT_CHARS = 50_000

# Minimum spacing of model-progress events (loop/streaming/stream_loop).
MODEL_PROGRESS_MIN_INTERVAL_S = 5.0

# Poll interval of the stream loop's event queue (loop/streaming/stream_loop).
QUEUE_POLL_INTERVAL_S = 3.0

# Sub-agents running at once on one event loop, across every chat and user;
# further call_subagent dispatches wait their turn (subagents/dispatch).
SUBAGENT_MAX_CONCURRENT = 16

# Streaming deltas (answer text, thinking, tool arguments) are merged by
# ``delta_coalescer`` into at most one event per interval, or sooner once this
# many characters wait (loop/streaming/delta_coalescer).
DELTA_FLUSH_INTERVAL_S = 0.05
DELTA_FLUSH_CHARS = 256

# Longest a tool may stay suspended on a human decision (confirmations,
# questions). ChatRun and its Redis event stream outlive it, so infrastructure
# cannot expire before a legitimate user wait does
# (interaction/confirmation, interaction/user_questions).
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
# (runs/events/writer, subagents/sessions).
HUMAN_INTERACTION_STREAM_TTL_SECONDS = (
    HUMAN_INTERACTION_MAX_WAIT_SECONDS + HUMAN_INTERACTION_STREAM_RECOVERY_GRACE_SECONDS
)

# Idle time after which per-chat confirmation and question state with nothing
# pending is dropped (interaction/confirmation, interaction/user_questions).
HUMAN_INTERACTION_IDLE_TTL_S = 1800

# Most questions one ask_user_question request may hold; the model request and
# the browser answer share this cap (interaction/user_questions, mcp/callbacks,
# chat/operations/schemas).
MAX_USER_QUESTIONS = 8

# Rough size of one attachment handle block, reported to the frontend so its
# context gauge estimates what the backend actually injects for a staged file
# (context/additions/file_context, api/routes/v1/models).
ATTACHMENT_HANDLE_EST_CHARS = 300

# Citation title and snippet limits (citations/extraction, anchor).
CITATION_TITLE_MAX = 120
CITATION_SNIPPET_MAX = 3000
CITATION_WHOLE_SNIPPET_MAX = 500

# ── 正则 ─────────────────────────────────────────────────────────────────

# A "file_id" field in a tool result (context/additions/workspace_hooks).
FILE_ID_RE = re.compile(r'"file_id"\s*:\s*"([A-Za-z0-9_\-]+)"')

# An HTTP 4xx/5xx status in a model error text (loop/streaming/stream_events). Every
# match starts with HTTP_ERR_PREFIX, case-sensitively: the caller finds that
# literal first and runs the regex only from there.
HTTP_ERR_PREFIX = "HTTP"
HTTP_ERR_RE = re.compile(re.escape(HTTP_ERR_PREFIX) + r"\s*[45]\d\d")

# A citation anchor id such as "e12" (citations/allocator).
CITATION_ANCHOR_RE = re.compile(r"^e(\d+)$")
