# Data Model Overview

> Last updated: 2026-12-31

The data-access layer lives in `src/backend/core/foundation/db/`: ORM models are split by domain into the `models/` package and can all be imported with `from core.foundation.db.models import X`; the tables of a feature module are in its own `features/<module>/models.py`, the repository layer sits in `repository/`, and the engine and sessions in `engine.py`. Development uses SQLite, production PostgreSQL — `models/column_types.py` defines two dialect-aware types shared by all models: `JSONType` (automatically upgraded to JSONB on PostgreSQL) and `INETType` (INET on PostgreSQL).

```
core/foundation/db/
├── engine.py            # Engine, sessions, thread budget
├── bootstrap.py         # Creates and reconciles tables at startup (SQLite and Community Edition)
├── threads.py           # Runs database work in threads
├── models/              # ORM models, one file per domain
│   ├── identity.py      # Users, local accounts, folders, API keys
│   ├── chat.py          # Conversations, messages, compaction checkpoints
│   ├── chat_runs.py     # Runs, task numbers, steering
│   ├── project.py       # Project workspaces
│   ├── artifact.py      # Artifacts, content blocks
│   ├── config.py        # Model providers, system configuration
│   ├── admin.py         # Skills, MCP, plugins
│   ├── agent.py         # Sub-agents, plan mode
│   ├── logs.py          # Tool, sub-agent and skill call logs, execution ledgers
│   ├── memory.py        # Profile memory, write queue, sanitizer rules
│   └── evolution.py     # Evolution evidence, candidates and releases
├── repository/          # Queries shared by several packages
├── personal/            # File-name rules of My Space
├── revisions/           # Cross-process change counters: a write moves one, processes refresh their caches by it
└── upgrades/            # Upgrade code that runs once, frozen
```

Enterprise-only models live under `src/backend/edition_ee/db/models/` and are re-exported by `core.foundation.db.models` in the full build. The CE-derived tree physically removes that directory and replaces the export facade with an overlay. The feedback model is `feedback.py` in that package.

## Table Groups

Tables marked "(Enterprise Edition, EE)" belong to the `EE_ONLY_TABLES` set and are not created in the Community Edition (see the boundary section below).

### Users and teams (models/identity.py)

| Table | Purpose |
|---|---|
| `users_shadow` | User shadow table: master record for locally registered or user-center-synced users; the `metadata` JSONB holds per-user switches |
| `local_users` | Local-account sensitive data (Argon2id password hash, status, contacts), 1:1 with users_shadow |
| `user_folders` | MySpace personal folder tree (NULL parent = root) |
| `user_api_keys` | Personal API keys — call the agent over HTTP as the user |
| `invite_codes` (Enterprise Edition, EE) | Invite codes: single-use, may pre-bind team and role |
| `teams` (Enterprise Edition, EE) | Teams; may also be auto-created from external SSO departments (source=sso_auto) |
| `team_members` (Enterprise Edition, EE) | Team membership (users N:M teams, with roles) |
| `team_folders` (Enterprise Edition, EE) | Team folder tree |

### Chat (models/chat.py)

| Table | Purpose |
|---|---|
| `chat_sessions` | Session master table (title, mode flags, project mount, share scope) |
| `chat_session_user_states` | Per-user session state (pin / favorite) |
| `project_members` | Visibility whitelist for team projects (applies when `projects.visibility = members`; the project creator and team owner always see the project) (EE) |
| `chat_messages` | Messages: role, content, tool-call JSON, extra data |
| `chat_runs` | Streaming runs: decouple AI tasks from the HTTP connection; support resume and crash recovery |
| `message_feedback` | Likes/dislikes with optional comments |
| `chat_sandbox_snapshots` | Per-chat persistent-sandbox snapshot pointers (environment restore with OpenSandbox) |

### User feedback (edition_ee/db/models/feedback.py)

| Table | Purpose |
|---|---|
| `user_feedback` (Enterprise Edition, EE) | User problems/suggestions, references to up to eight screenshots, review state, and GitHub Issue delivery results; review and publishing states are separate so remote failures can be retried safely |

### Projects, artifacts, and content blocks (models/project.py, models/artifact.py)

| Table | Purpose |
|---|---|
| `projects` | Projects (workspaces; personal / team kinds; team columns stay NULL in CE) |
| `project_favorites` | Project stars (per user, not visible to others) |
| `artifacts` | Artifact registry: uploaded files and AI-generated files (reports, charts) alike |
| `content_blocks` | Editable content-block KV: release notes, capability-center copy, the prompt hub (`id=prompt_hub`), etc. |
| `prompt_pool_versions` | Prompt version pool version rows: primary key `(kind, version_id)`, `parts` JSON, `revision` version counter, `seeded_part_ids` built-in parts already offered |
| `prompt_pool_active` | The version each kind currently runs; foreign key `RESTRICT`, so an active version cannot be deleted |
| `prompt_pool_kinds` | Administrator-created prompt kinds (tabs) |

The prompt version pool used to live in the single `content_blocks` row `id=prompt_versions`; it is now split into the three tables above (converted once by migration `promptpool01` / CE `ce_0055` / the SQLite schema reconcile; see [Prompt System](../modules/prompts.md)).

### Knowledge base (models/knowledge.py)

| Table | Purpose |
|---|---|
| `kb_spaces` | Knowledge-base spaces |
| `kb_documents` | KB documents (upload, parse, index status) |
| `kb_chunks` | Parent-chunk storage (context tier of parent-child retrieval; child vectors live in Milvus) |
| `catalog_overrides` | Runtime enable/disable overrides layered over catalog.json |

### Models and system config (models/config.py)

| Table | Purpose |
|---|---|
| `model_providers` | OpenAI-compatible model endpoints (DB-backed model config) |
| `model_role_assignments` | Role → model mapping (main / summarizer / router, at most one per role) |
| `system_configs` | External service config KV (data warehouse, KB, industry APIs, file parser) |
| `model_pricing` (Enterprise Edition, EE) | Model pricing for token billing |

### Skills and MCP (models/admin.py)

| Table | Purpose |
|---|---|
| `admin_skills` | DB-backed skills (admin global skills + user private skills, owner-isolated) |
| `admin_prompt_parts` | DB-backed prompt parts (override filesystem prompts; read at runtime in CE too, hence not EE-only) |
| `admin_mcp_servers` | DB-backed MCP server configs (including user self-service remote HTTP/SSE MCPs) |
| `marketplace_submissions` | User requests to list a private skill on the marketplace (the submission endpoint is kept in CE) |
| `marketplace_visibility_grants` (EE) | Marketplace item visibility whitelist (shared by the skill/plugin/sub-agent marketplaces; grants by user/team/role) |
| `admin_skill_drafts` (Enterprise Edition, EE) | Auto-distilled candidate skill drafts pending admin review |
| `sandbox_rebuilds` (Enterprise Edition, EE) | Records of admin-triggered sandbox image rebuilds |

### Agents and plans (models/agent.py)

| Table | Purpose |
|---|---|
| `user_agents` | Custom sub-agents (admin- or user-created, bound to skills / MCP / KB) |
| `plans` / `plan_steps` | Plan-mode plans and steps (expected skills / agents, execution status) |

### Automation and batch (models/automation.py)

| Table | Purpose |
|---|---|
| `scheduled_tasks` | Automation scheduled tasks (cron expressions, retry policy) |
| `scheduled_task_runs` | Scheduled-task run history |
| `distillation_runs` (Enterprise Edition, EE) | Skill-distillation queue + audit (at most one row per chat_id) |

### Memory (models/memory.py)

| Table | Purpose |
|---|---|
| `profile_memory` | L1 profile memory: a bounded markdown dossier frozen and injected at session start (L2/L3 vectors and graphs live in Milvus / Neo4j, not in the relational DB) |
| `memory_sanitizer_rules` | Runtime-added/disabled sensitive-word scrubbing rules (read in CE too, hence not EE-only) |
| `memory_audit` (Enterprise Edition, EE) | Full audit trail of memory reads/writes/deletes/rejected writes |

### Logs and audit (models/logs.py)

| Table | Purpose |
|---|---|
| `tool_call_logs` | One row per MCP / built-in tool execution |
| `subagent_call_logs` | Complete execution records of sub-agents / plan steps |
| `skill_call_logs` | Skill triggers (view / run_script / auto_load) |
| `audit_logs` (Enterprise Edition, EE) | User-facing audit of critical operations |

## Alembic Migrations

- **EE main chain**: 93 migrations under `src/backend/alembic/versions/`, evolving from the initial schema (including structural moves such as MCP-to-streamable-http and the retirement of the office MCPs in favor of skills). Common commands: `alembic upgrade head`, `make migrate-new msg="..."` (autogenerate is driven by `core/foundation/db/models` metadata);
- **Startup fallback**: the lifespan hook `_startup_ensure_tables` in `api/app.py` calls `core/foundation/db/engine.py::init_db`, which idempotently fills in missing tables for the SQLite dev database;
- **Independent CE chain**: the CE derived tree excludes the entire main chain; the overlay supplies a single baseline, `ce/overlay/src/backend/alembic/versions/ce_0001_initial.py` — `create_all` directly from CE-only SQLAlchemy metadata, dialect-aware on SQLite and PostgreSQL. Subsequent CE schema evolution appends regular migrations on that chain.

## The CE/EE Table Boundary (edition_ee/db/edition_tables.py)

EE ORM classes are concentrated under `edition_ee/db/models/`, a package physically absent from the CE derived tree. Full-source validation uses `edition_ee/db/edition_tables.py::EE_ONLY_TABLES`, while the release gate independently forbids the same 21 tables:

```
teams · team_members · team_folders · invite_codes        # multi-tenancy / SSO / invites
roles · role_assignments                                  # organization role model
chat_session_user_states                                  # per-member state for shared team chats
kb_grants                                                 # per-user / per-team KB grants
marketplace_visibility_grants                             # scoped marketplace visibility
audit_logs · memory_audit                                 # audit (CE contains no implementation or table)
model_pricing                                             # billing
data_sources · ds_table_meta · ds_column_meta · ds_golden_sql # data sources / metadata governance
gateway_virtual_keys                                      # external model-gateway virtual key mirror
sandbox_rebuilds · admin_skill_drafts · distillation_runs # sandbox rebuilds / skill distillation
user_feedback                                             # feedback review / GitHub Issue publishing
```

In the full source checkout, `ce_create_all(bind)` filters those names and cross-boundary foreign keys on a cloned MetaData for local boundary validation. The actual CE tree never imports EE ORM at all; its overlay clones only the registered CE metadata and defensively strips any foreign key whose target table is absent. Adding an EE model therefore requires coordinated updates to `EE_ONLY_TABLES`, the forbidden-table contract in `ce/manifest.yaml`, and any affected overlay.

A few tables that *look* EE but are required by CE are deliberately excluded from the set: `admin_prompt_parts` (read by the prompt runtime), `memory_sanitizer_rules` (queried unconditionally by the scrubbing gate), `admin_skills` / `admin_mcp_servers` (personal self-service capabilities, owner-isolated), and `marketplace_submissions` (CE keeps the submission endpoint).

## Related Source

| Topic | Path |
|---|---|
| Shared ORM / EE ORM | `src/backend/core/foundation/db/models/`, `src/backend/edition_ee/db/models/` |
| Feedback model / repository | `src/backend/edition_ee/db/models/feedback.py`, `edition_ee/db/repository/feedback.py` |
| Engine and startup table creation | `src/backend/core/foundation/db/engine.py` |
| Repository layer | `src/backend/core/foundation/db/repository/` |
| CE/EE table boundary | `src/backend/edition_ee/db/edition_tables.py` |
| EE migration chain | `src/backend/alembic/versions/` |
| CE migration baseline | `ce/overlay/src/backend/alembic/versions/ce_0001_initial.py` |
| Prompt version pool service | `src/backend/core/agent/prompt_pool/versions.py` |
| Authoritative edition boundary | [Editions](../editions/overview.md) |
