"""Shared database constants: column vocabularies, reserved id prefixes, schema defaults.

Owner module for ``core/db``. Imports only the standard library; ORM models,
repositories and upgrade routines import from here, never the reverse.
"""

from __future__ import annotations


# ── 取值词表 ────────────────────────────────────────────────────────

#: 工具面范围（``chat_modes.tool_scope``，用于 core/chat 的模式装配与校验）。``all`` = 不额外收窄（标准模式：跟随 catalog 与用户自身授权）；
#: ``restricted`` = 只装配本行显式列出的 MCP / 技能 / 插件（极速模式与自定义模式）。
TOOL_SCOPE_ALL = "all"
TOOL_SCOPE_RESTRICTED = "restricted"

#: 思考强度档位（``chat_modes.effort``，core/chat/mode_validation 校验）；与前端 ``ThinkingEffort`` 同集合。
EFFORT_VALUES = ("fast", "medium", "high", "max")

# Chats the run journal creates for non-chat agent entry points (batch-job sub-agents,
# ``core.runs.binding.durable_run_binding``): bookkeeping for a run, with no
# conversation of their own. Unlike reserved chats they stay reachable by id — their
# runtime reads them like any chat (approval policy, history) — but no listing shows them.
BACKGROUND_CHAT_PREFIX = "internal_"

# Side chats (``core.chat.side_chats``): hidden child conversations opened from a passage
# of an ordinary chat. Like background run chats they stay reachable by id through normal
# owner access (messages, stream, delete), but no ordinary listing shows them; their
# parent lists them instead. They are not forkable and not shareable.
SIDE_CHAT_PREFIX = "side_"

# ``users_shadow.user_id`` prefix of what stands in for a deleted user, so that the usage of the
# account stays in billing (enterprise edition). It is no account: nobody signs in as it.
DELETED_USER_PREFIX = "deleted:"

# Revision row bumped with every model-config write; core/db/model_config_revision and core/models/config read it to drop caches.
MODEL_CONFIG_REVISION_KEY = "model_config_revision"

# Unique indexes keeping one live personal file per folder/name; personal_file_names builds them,
# local_personal_file_upgrade recognises conflicts by these names (persisted in the schema).
PERSONAL_FILE_INDEX_NAMES = ("uq_personal_file_folder_name", "uq_personal_file_root_name")

# Server defaults added with columns when a database without Alembic is reconciled
# (core/db/personal_schema for CE, edition_ee/db/edition_tables for EE).
CE_BOOTSTRAP_SERVER_DEFAULTS = {
    ("admin_skills", "dep_status"): "ready",
    ("user_agents", "plugin_ids"): "[]",
    # Desktop/no-Docker databases are evolved by metadata reconciliation rather
    # than Alembic.  These defaults preserve existing rows and also keep an
    # older rollback target able to insert into the upgraded tables.
    ("chat_runs", "run_phase"): "accepted",
    ("chat_runs", "operation_seq"): "0",
    ("chat_runs", "snapshot_version"): "0",
    ("chat_runs", "last_operation_safety"): "replayable",
    # SQLite rejects non-constant defaults in ALTER TABLE ADD COLUMN.  Current
    # code always writes the real timestamp; this sentinel only backfills
    # historical rows and keeps a pre-column rollback release able to insert.
    ("chat_runs", "updated_at"): "1970-01-01 00:00:00",
    ("profile_memory", "revision"): "0",
    ("profile_memory", "effect_receipts"): "{}",
}


# ── 限制与超时 ───────────────────────────────────────────────────────

# Rounds an agent gets per task when it sets none (sub-agent runs; the agent's own chat).
DEFAULT_AGENT_MAX_ITERS = 50

#: 调用方没给页长时用多少条一页（core/db/paging、artifact 仓储与路由）。没有上限：页长由调用方决定。
DEFAULT_PAGE_SIZE = 20
