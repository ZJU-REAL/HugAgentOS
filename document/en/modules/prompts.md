# Prompt System

> Last updated: 2026-08-24

System prompts in HugAgentOS are not hardcoded strings — they form a **DB-first, file-fallback, versioned** assembly system: at runtime, the main agent's prompt is assembled from the parts of the active version stored in the database; administrators maintain multiple versions in the Config console and activate them with one click; the whole thing can be exported as a snapshot and migrated across environments. Markdown files on disk serve only as the first-deployment seed and the fallback when the DB is unavailable.

## Assembly (prompts/prompt_runtime.py)

`build_system_prompt(config, ctx)` is the single entry point for the main agent's system prompt, called by `core/agent/assembly/build.py` on every agent build. Resolution priority:

```
1. Active pool version       the kind="system" version that prompt_pool_active points to (a prompt_pool_versions row)
   (rows in the AdminPromptPart table may override individual parts by part_id,
    for backward compatibility with the older admin UI)
2. Filesystem parts          prompts/prompt_text/default/system/*.system.md
   (provider="filesystem"; directory overridable via the PROMPT_DIR env var)
3. Inline template           provider="inline" / PROMPT_INLINE_TEMPLATE
4. Hardcoded minimal prompt  prompts/provider.py::hardcoded_minimal_system_prompt()
                             — guarantees a non-empty prompt
```

Fallback parts (used when the DB is empty) are 5 files, concatenated in filename order:

```
src/backend/prompts/prompt_text/default/system/
├── 00_role.system.md          # role definition
├── 10_constraints.system.md   # anti-hallucination hard constraints
├── 20_tools.system.md         # tool-usage policy
├── 30_workflow.system.md      # workflow
└── 40_format.system.md        # output format + [ref:tool-N] citation contract
```

After the base prompt, runtime appends dynamic sections per context: the tools & skills notice (`_TOOLS_AND_SKILLS_NOTICE`), the lightweight KB catalog (`prompts/kb_lite_section.py`), the project-mode section (`prompts/project_section.py`, injected only for project chats), the code-execution segment and batch-mode hint (appended by `core/agent/assembly/`), and the sub-agent routing table (`core/agent/subagents/prompts.py::build_subagent_prompt_section`).

### Caching

Prompt assembly uses the following caches; pool reads go straight to the database:

| Cache | TTL | Notes |
|---|---|---|
| Version pool reads | Not cached | Reads the `prompt_pool_*` rows directly; there is no in-process payload cache. Saves by another worker are visible on the next read without repeated browser refreshes or inter-process notifications. Callers receive independent copies |
| Template cache `_prompt_cache` | 300 s | key includes provider, parts, DB/active versions and a SHA-256 canonical hash of the **complete** dynamic context (all project instructions, the complete files manifest, tool definitions, MCP/KB sets and future template variables). The key stores the hash, never a truncated/plaintext project value. `{now}` remains a day-granularity placeholder so stable prefixes keep provider-cache hits |
| DB parts preload `_db_parts_preloaded` | preloaded at startup via `warmup_prompt_cache()`, reloaded after writes | first request never queries the DB |
| DB version `_db_version_cache` | 30 s | `MAX(admin_prompt_parts.updated_at)` as a cache-busting version string |

Console version edits, activation and snapshot imports call `invalidate_prompt_cache()`, which cascades and immediately re-warms.

Pool management and runtime assembly share this read path. After an active version is saved, other workers read the latest content; the system template is rebuilt using the active version timestamp, and desktop templates use the complete context hash. Editing an inactive version does not activate it, and model requests already in flight are not rewritten.

### Execution manifest and runtime binding

Before an Agent can execute, `core/foundation/harness/execution_manifest.py::PromptManifestBuilder` records the exact final request surface. Every ordered prompt section records `id`, origin, trust level, priority, cache class, budget, token estimate, content hash and version. Every final tool definition similarly hashes its name, complete description, canonical parameter schema, permission policy and recovery policy. Tool definitions are sorted by stable id; prompt sections retain their deliberate prefix order.

The builder emits `prompt_hash`, `prompt_manifest_hash`, `tool_manifest_hash`, `context_hash` and one `aggregate_hash`. Manifest construction and AgentScope model input consume the same run-scoped frozen tool/skill snapshot, so the recorded surface cannot differ from the request. Progressive plugin activation invalidates that snapshot and publishes an explicit next `surface_generation` before the next model call.

The Runtime Binder attaches this sanitized manifest to the run's recursively immutable Asset Bundle and indexes it by the real `run_id`; the bundle's memory-policy reference includes the real `workspace_id`. Nested manifest/ref containers reject in-place mutation, while serialized exports are detached mutable copies. Evolution Episodes persist that bundle after the response, so the request can be audited without re-resolving assets that may have changed.

Prompt text, project instructions, file names, tool descriptions and schemas are hashed from their complete canonical content but are **not copied as plaintext** into the manifest or logs. The persisted context contains only hashes, counts/sizes and public references such as workspace/project ids.

### Canonical Context IR

Immediately before every model call, `core/agent/context/assembler.py` converts the complete request context into immutable `ContextItem` records. User input, assistant history, account identity, frozen memory, project/file material, attachments, tool calls/results, compaction summaries, steer messages and harness reminders therefore carry machine-readable `kind`, `origin`, `trust`, visibility, priority, item budget, truncation policy, content reference/hash, cache class and creation sequence. Compatibility rendering may still use a `user` role for memory and mid-turn reminders, but their provenance is no longer inferred from XML tags or from that role.

`ContextAssembler` applies a deterministic order and an explicit message budget: the model window minus a 15% response reserve and the canonical final-tool-schema reserve. Critical system/current-user items cannot be silently displaced; optional items are selected by priority; text and tool outputs use declared head/tail policies; and every tool call/result pair is kept, shortened or excluded as one unit. The sanitized context manifest explains every inclusion, truncation and exclusion without retaining plaintext. Its hash is folded into the request's `context_hash` and `aggregate_hash`, then rebound to the run's Asset Bundle.

`core/agent/context/messages/adapter.py::AgentScopeContextAdapter` is the sole Context IR ↔ AgentScope message conversion seam. Persisted session metadata survives history replay, while final model roles and SSE behavior remain compatible. `ManifestBoundAgent` performs final assembly through the public `Agent.reply` path after the run-scoped tool/skill surface has been frozen.

## Prompt version pool (prompt_pool_*)

The pool stores multiple prompt sets row by row in three tables; the service layer is `core/agent/prompt_pool/versions.py` (reads and writes go through `core/agent/prompt_pool/storage.py`):

| Table | Holds |
|---|---|
| `prompt_pool_versions` | Primary key `(kind, version_id)`; `name`, `description`, `parts` (JSON), `revision` (version counter, +1 on every save, used to tell whether the version changed after the editor loaded it), `seeded_part_ids` (built-in parts already offered to this version), update time and updater |
| `prompt_pool_active` | `kind → version_id`, the version each kind currently runs; a `(kind, version_id)` foreign key to `prompt_pool_versions` with `RESTRICT`, so the database itself refuses to delete an active version |
| `prompt_pool_kinds` | Administrator-created kinds (tabs); built-in kinds live in code and are not stored here |

Concurrent-save rules:

- **Only its own row**: saving a version updates just that row in `prompt_pool_versions`; editing version A never touches version B, the activation map or custom kinds, so administrators saving different versions at the same time do not affect each other.
- **Stale saves merge automatically**: the editor sends the copy it loaded (`base`) and its `revision`. If someone saved that version since, the server (`core/agent/prompt_pool/merge.py`, `prompt_storage.save_merged`) merges part by part, then line by line inside a part both sides changed. Only where both changed the same lines does the later save win, and the other text is kept as a new version `<id>-conflict-<time>` (its name carries "冲突副本"), which the editor shows as a notice. A version deleted in the meantime is recreated from the saved edits. Nothing blocks the editor and no conflict markers are written. Calls without `revision` / `base` (scripts, older clients) are written as is.
- **Part edits merge**: editing, reordering or seeding a single part re-reads the latest parts under a row lock and changes only the target part, instead of writing back the editor's stale copy.
- **409 only on create**: creating a version whose id already exists returns HTTP 409; saving an existing version no longer does.
- **Seeding only adds parts never offered before**: `seed_from_filesystem()` adds to a default version only the built-in md parts it has never been offered (offered part ids are recorded in `prompt_pool_versions.seeded_part_ids`), so built-in parts an administrator deleted stay deleted. Admin GET requests no longer write to the database.
- **The active version cannot be deleted**: the foreign key rejects it; activate another version first.

The previous layout kept the whole pool in a single `ContentBlock(id="prompt_versions")` row (payload `{active, versions, custom_kinds}`) rewritten as one document on every save. On upgrade it is **converted once** into the three tables: FULL runs migration `promptpool01`, CE runs `ce_0055`, and SQLite does it during the startup schema reconcile (`core/foundation/db/engine.py`). The conversion logic lives in `core/foundation/db/upgrades/prompt_pool_upgrade.py`, and the old row is no longer read afterwards. Cross-environment snapshots keep the legacy document shape `{active, versions, custom_kinds}` (see "Cross-environment migration" below).

- **Six kinds** (`VALID_KINDS`): `system` (main agent), `code_exec` (code-execution segment), `distillation` (skill distillation), `plan_mode` (plan mode), `subagents` (independent prompts for the platform-default Explorer, Worker, and Reviewer), and `turbo` (the standalone turbo-mode prompt).
- Each version carries `(kind, id, name, description, parts[])`, a part being `{part_id, display_name, content, sort_order, is_enabled}`.
- **API**: `list_versions / get_version / upsert_version (with from_id cloning) / delete_version (active version cannot be deleted) / activate_version`; activation immediately invalidates runtime caches.
- **Seeding**: `seed_from_filesystem()` turns the on-disk markdown into default versions on cold start and idempotently fills the three `subagents/default` role parts; it also runs two one-time migrations — renaming `system/v4 → system/default`, and extracting `system/90_plan_mode` out of system versions into a new `plan_mode/default` version.
- Startup also idempotently seeds the project-mode part into the active system version (`prompt_runtime.py::ensure_project_mode_part_seeded`), and backfills newly added markdown files into each built-in kind's `default` version. The convention that teaches the model how to handle `<system-reminder>` lives in `code_exec/system/40_system_reminder_convention` and is assembled only with the code-execution segment.

### Config console

Management lives under "Prompt Management" in the Config console, backed by `api/routes/v1/prompt_management.py` (`CONFIG_TOKEN` auth):

The frontend version tabs expose only `system / turbo / plan_mode / code_exec /
distillation`. The backend still stores and seeds `subagents`, resolves it at
runtime, and carries it in cross-environment snapshots, but it is no longer an
editable Config tab. The three built-in roles and their read-only prompts now
appear on the user-facing **Sub-agents** page, where each user manages only
their own enablement state.

| Endpoint | Function |
|---|---|
| `GET/POST/PUT/DELETE /v1/admin/prompts/versions...` | Pool CRUD (per kind) |
| `POST /v1/admin/prompts/versions/{kind}/{id}/activate` | Activate a version |
| `GET/PUT/DELETE /v1/admin/prompts/parts/{part_id}` | Edit parts of the active version |
| `PUT /v1/admin/prompts/order` | Reorder parts |
| `POST /v1/admin/prompts/preview` | Preview the *actual* runtime assembly (including the code-execution segment and tool appendix — identical to what the agent sees) |
| `GET/POST /v1/admin/prompts/export` / `import` | Part-level export/import |

## Scenario prompts

| kind | Runtime consumer | Resolution order |
|---|---|---|
| `code_exec` | `core/agent/assembly/` appends this segment (the code-capability prompt) to the system prompt when `CODE_CAPABILITY_ENABLED=true`; the single source of truth is `core/agent/prompt_pool/rendering.py`, also used by the console preview | active DB version → `prompts/prompt_text/code_exec/system/*.system.md` |
| `distillation` | Skill distillation (`features/distillation/`, distilling conversation trajectories into reusable skills) | active DB version → `prompts/prompt_text/distillation/skill_distiller.system.md` |
| `plan_mode` | The plan-generation sub-agent (`orchestration/plans/`) | active `plan_mode` DB version → legacy `system/90_plan_mode` part → `prompts/prompt_text/plan_mode/plan_mode.system.md` → hardcoded fallback |
| `turbo` | Turbo mode (when the chat-mode picker is set to Turbo, `core/agent/assembly/` **replaces** the assembled main system prompt with this one). The tool set is admin-configurable via Config "System Config → Turbo" (`turbo.mcp_server_ids`, defaulting to internet search / web fetch / KB retrieval, **independent of catalog enable/disable state**); explicitly summoned skills / @sub-agents / plugins may join per turn (`turbo.manual_invoke_enable`); the react-iteration cap is configurable (`turbo.max_iters`, default 4). The single source of truth is `prompt_version_service.render_turbo_system_prompt()` | active `turbo` DB version → `prompts/prompt_text/turbo/turbo.system.md` → hardcoded fallback |
| `intent_router` | User intent recognition (the strategy text appended to the end of the main request when the intent router, `mode_slug=auto`, recognizes a turn: decision principles plus the "smart keep" principle). The candidate list, current mode and JSON-only requirement are appended at runtime by `core/chat/modes/route_decision.py` | active `intent_router` DB version → `prompts/prompt_text/intent_router/intent_router.system.md` |
| `evaluation_gate` | Answer evaluation gate (when the evaluation gate is on, the principles for deciding after each answer whether to ask the user to rate it). The annotations of already rated / gated answers and the JSON-only requirement are appended at runtime by `core/chat/evaluation/gate.py` | active `evaluation_gate` DB version → `prompts/prompt_text/evaluation_gate/evaluation_gate.system.md` |
| `automation_task` | Scheduled tasks (appended together with the `list_task_history` tool when the main agent runs a scheduled trigger; user follow-ups, sub-agents and loop tasks do not get it) | active `automation_task` DB version → `prompts/prompt_text/automation_task/automation_task.system.md` |

Sub-agents do not use the full pool assembly: `prompt_runtime.py::build_subagent_system_prompt()` builds around the user-defined `system_prompt`, reusing the `20_tools_policy` / `65_citations` / `60_format` parts from the active version (or files). See [Chat & Agent Orchestration](chat.md).

## Prompt Hub (prompt_hub)

The Prompt Hub is an end-user template gallery stored in `ContentBlock(id="prompt_hub")`:

- **Frontend read**: `GET /v1/content/docs` (no auth) returns the `prompt_hub` list; `src/frontend/src/components/chat/ComposerAddMenu.tsx` renders it in the input area for one-click insertion.
- **Admin write**: `PUT /v1/content/docs/prompt_hub` (`CONFIG_TOKEN`), edited via `src/frontend/src/components/admin/PromptHubEditor.tsx`.

## Cross-environment migration

Prompts live only in the database and never ship with code; migration across environments (dev → staging → production) relies on snapshots:

### HTTP endpoints (api/routes/v1/content.py)

| Endpoint | Description |
|---|---|
| `GET /v1/content/prompts/export` | Export the version pool (assembled from the three tables into the legacy `{active, versions, custom_kinds}` document) plus the `prompt_hub` block as a snapshot JSON (decoupled from `page_config`, so no branding fields ride along) |
| `POST /v1/content/prompts/import?overwrite=true` | Import a snapshot (the pool part is written back into the three tables); **caches for** `prompt_version_service` and `prompt_runtime` **are invalidated automatically** — no backend restart needed |

Both require `CONFIG_TOKEN` (or a session with the `can_system_config` capability). Snapshots are validated against `PROMPT_BLOCK_MAP`, so docs snapshots and prompt snapshots cannot be imported through the wrong endpoint.

The same flow works for offline production (image-pack delivery, persistent DB volume): copy the snapshot in alongside the image pack and `curl -X POST .../v1/content/prompts/import` inside the backend container — no restart required. When migrating to a differently-branded environment, review the snapshot manually and rewrite brand-specific wording in context before importing (never do mechanical find-and-replace).

## Source map

| Topic | Path |
|---|---|
| Runtime assembly + caching | `src/backend/prompts/prompt_runtime.py` |
| Providers (filesystem/inline/minimal) | `src/backend/prompts/provider.py` |
| Config (provider/parts/PROMPT_DIR) | `src/backend/prompts/prompt_config.py`, `prompts/config/default.json` |
| Version pool service | `src/backend/core/agent/prompt_pool/versions.py`, `core/agent/prompt_pool/storage.py` |
| Save merging | `src/backend/core/agent/prompt_pool/merge.py` |
| Version pool table models | `src/backend/core/foundation/db/models/prompt_pool.py` |
| Legacy document → rows conversion | `src/backend/core/foundation/db/upgrades/prompt_pool_upgrade.py`, migration `alembic/versions/promptpool01_prompt_pool_rows.py` (CE: `ce_0055_prompt_pool_rows.py`) |
| Console routes | `src/backend/api/routes/v1/prompt_management.py` |
| Migration endpoints (export/import) | `src/backend/api/routes/v1/content.py`, `core/workspace/site_content/snapshots.py` |
| System prompt fallback files | `src/backend/prompts/prompt_text/default/system/` |
| Scenario prompt fallbacks | `src/backend/prompts/prompt_text/{code_exec,distillation,plan_mode,turbo}/` |
| Dynamic sections | `src/backend/prompts/kb_lite_section.py`, `prompts/project_section.py` |
| Prompt Hub frontend | `src/frontend/src/components/chat/ComposerAddMenu.tsx`, `components/admin/PromptHubEditor.tsx` |
