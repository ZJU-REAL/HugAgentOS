# Agent Skill System

> Last updated: 2026-06-11

A skill is HugAgentOS's standard vehicle for "teaching the model a workflow": one skill = one directory whose core is a `SKILL.md` playbook with YAML frontmatter, plus any number of scripts, templates and reference assets. Skills follow **progressive disclosure** — the system prompt only carries each skill's name, description and directory path; the model reads the full playbook on demand and then drives the sandbox to execute the skill's scripts.

Division of labour with [MCP tools](mcp-tools.md): MCP servers are *programmatic atomic capabilities* (one call, one function), skills are *knowledge-encoded workflows* (teaching the model to compose bash, file tools and MCP calls into complex jobs). The office suite (Word/Excel/PPT/PDF) is the canonical example of a capability migrated from MCP form to skill form — each skill vendors its own CLI engine and runs inside the sandbox.

## Desktop capability fault isolation

The desktop chat factory degrades individual capabilities instead of failing the entire turn:

- Local skill instructions, scripts and added files may change. New tasks read the current installation; running tasks retain a separate revision and use writable execution copies, so query outputs do not change the verified task snapshot.
- Preparation includes skills offered in the current turn and their dependencies, not every resolved local skill. Missing files, failed preparation or unavailable dependencies remove the affected capability while other tools and conversation remain available.
- Busy paths and link conflicts trigger view repair or a fresh isolated view. Persistent failures suspend the affected capability without deleting user files occupying the old path.
- Failed explicitly selected connectors and plugins with no tools produce conversational status and alternatives. The agent must not fabricate successful execution or silently switch a user-specified data source.
- Running skills retain their revision. Changed connector configurations cannot reconnect a new endpoint under the old identity. Disabling a skill, plugin or connector rejects subsequent affected calls without ending ordinary conversation.
- Legacy task recovery retains original bytes; if that version is no longer recoverable, only the affected skill is suspended instead of replaying modified scripts.

Download integrity, path containment and account ownership checks remain enforced; degradation never grants rejected permissions. Changes are confined to capability preparation/loading/call boundaries, not the harness scheduler. A desktop backend containing this change is required.

## Anatomy of a skill

```
<skill-id>/
├── SKILL.md          # required: frontmatter (name/description/version/tags) + playbook body
├── scripts/…         # optional: executable scripts (.py/.js/.sh/.r)
├── reference/…       # optional: reference docs, templates, fonts, any assets
└── _scripts.json     # optional: script whitelist (auto-detected by extension when absent)
```

Parsing and data structures live in `core/capabilities/skills/skill_spec.py`: `AgentSkillMetadata` (lightweight, for listings) and `AgentSkillSpec` (full instructions, for execution). When `_scripts.json` is missing, `loading/script_discovery.py` builds the whitelist from file extensions automatically.

## Skill sources and storage

Skills have two sources; on an id clash the database wins (`core/capabilities/skills/loading/loader.py`):

| Source | Location | Priority | Notes |
|---|---|---|---|
| built-in | `src/backend/extensions/skills/default/` | 0 | Shipped with the code, always on |
| admin | the `admin_skills` table | 75 | Every skill written through the product: admin console, marketplace, plugins, distillation, evolution, users' own |

The desktop app adds a cloud source (its capability store, priority 150). The former user/project directory
sources and `HUGAGENT_{ADMIN,USER,PROJECT}_SKILLS_DIR` / `HUGAGENT_DISABLE_{ADMIN,USER,PROJECT}_SKILLS` were removed.

The database manages versions (`admin_skills` holds the current one, `admin_skill_versions` the history); object
storage holds only the **latest version** of each skill's files (`core/capabilities/skills/store/`). On the server,
every read and write goes through that one package:

| Module | Role |
|---|---|
| `store/write.py` | The only way to write a skill row: `put` / `set_files` / `set_enabled` / `delete`; after the commit, `changed()` refreshes this process's caches |
| `store/hooks.py` | After any committed ORM write to `admin_skills`, publishes the touched skills on a background thread; a rollback publishes nothing |
| `store/publish.py` | Writes a skill to object storage: changed files first, `SKILL.md` last, then removals, then a marker (fingerprint plus per-file digests); `reconcile()` repairs anything missed at startup and every 10 minutes |
| `store/index.py` | Registers a run's skills from metadata: name, description (SKILL.md frontmatter) and `/workspace/skills/<id>`, reading no file |
| `store/read.py` | Reads one skill file for the backend (`view_text_file`, runtime hint), falling back to the database row while publication is pending |
| `store/local.py` | Local folders for sandboxes without object-storage mounts, syncing only changed skills by fingerprint |

Object-storage layout (`store/layout.py`): shared skills under `{ENVIRONMENT}/skills/shared/<id>/`, private ones
under `{ENVIRONMENT}/skills/users/<uid>/<id>/`, markers at `{ENVIRONMENT}/skills/.markers/<id>.json` (never mounted).
With `STORAGE_TYPE=local` the keys are directories under `STORAGE_PATH`. No new environment variables.

## extensions/skills layering: default vs marketplace

`src/backend/extensions/skills/` has two tiers with very different loading semantics:

- **`default/` — 12 built-in skills** (always-on; the built-in loader's single-level `glob("*/SKILL.md")` scan picks them up):

  | Skill | Purpose |
  |---|---|
  | `capability-guide-brief` | Quick answers to "what can you do" questions |
  | `pdf-editing` | PDF creation/merge/split/form-filling |
  | `officecli-docx` | Deep OOXML Word editing: TOC / fields / footnotes / equations / comments & tracked changes (officecli) |
  | `officecli-xlsx` | Deep OOXML Excel editing: pivot tables / sparklines / conditional formatting (officecli) |
  | `officecli-pptx` | Deep OOXML PPT editing: masters & layouts / connectors / per-slide screenshot QA (officecli) |
  | `officecli-word-form` | Fillable Word forms: content controls (SDT) + checkboxes + MERGEFIELD + document protection |
  | `officecli-academic-paper` | Academic typesetting: APA / Chicago / IEEE / MLA citations and cross-references |
  | `officecli-data-dashboard` | Excel dashboards: KPI cards + charts + sparklines |
  | `officecli-financial-model` | Excel financial models: 3-statement / DCF / LBO / sensitivity analysis |
  | `officecli-pitch-deck` | Fundraising pitch decks |
  | `morph-ppt` | Morph-transition animated decks (ships with 40 style packs) |
  | `morph-ppt-3d` | Morph decks with `.glb` 3D models and cinematographic camera moves |

  The last ten come from the open-source [OfficeCLI](https://github.com/iOfficeAI/OfficeCLI)
  project (Apache 2.0) and rely on the `officecli` single-file binary pre-installed in the
  sandbox images (`/usr/local/bin/officecli`; the version is pinned by `ARG OFFICECLI_VERSION`
  in the three sandbox Dockerfiles). Each skill's frontmatter prepends a Chinese trigger
  blurb to the upstream English `description`, and the upstream online-install section is
  replaced by this system's runtime/delivery-chain section. **OfficeCLI does not
  handle PDF** — reading, merging, splitting and form-filling still go through `pdf-editing`.

  The CLI baseline is `1.0.157` for both sandbox images and full desktop runtimes. Skills
  have been checked and synchronized against upstream commit
  [`2900a4a20f49`](https://github.com/iOfficeAI/OfficeCLI/commit/2900a4a20f49d6a94384d6ea7fb8cc0120999825)
  (2026-10-20), preserving this system's Chinese triggers and runtime/delivery rules.

- **`marketplace/` — 54 installable skill packages** (install-to-use): each directory holds the raw SKILL.md, referenced files and a `marketplace.json` manifest. Because they sit two levels deep at `marketplace/<slug>/SKILL.md`, the built-in loader **never** auto-loads them — before installation they don't appear in the catalog and aren't registered with agents; only an explicit install persists them.

  Industry skills (enterprise profiling, industry-chain analysis, industry news, etc.) are hard-wired to the [EE industry MCP servers](mcp-tools.md) and ship inside the Enterprise EE plugin `industry-knowledge-center` rather than here; `process-guidance` here is also **Enterprise EE**. The CE derivation strips them via `ce/manifest.yaml`.

## Injection: how skills enter the prompt

Skills are registered when `core/agent/assembly/build.py` builds the agent. The enabled set comes from the [catalog](catalog.md) `skills` section and the user/sub-agent configuration (private skills are filtered by `owner_user_id`). On the server, `store/index.py` builds one metadata-only loader per skill: the name, description and directory `/workspace/skills/<id>` in the prompt list come from the database's small columns and SKILL.md text, so **registering a skill reads no attachment, no disk and no object storage**. The desktop app still registers from its capability-store folders; local mode and draft runs register from local skill folders through `loader.register_skills_to_toolkit`.

The model reads SKILL.md through the restricted `view_text_file` tool (`core/agent/tools/reading/skill_tool.py::register_view_text_file`). On the server it parses `/workspace/skills/<id>/<path>` and fetches that one file from the copy the user may read (a shared skill or their own private one); another user's private skill is refused. An ordinary chat may read every skill its user can see; API, evaluation and project-environment runs may read only the skills registered or activated in that run. When SKILL.md is read the system:

1. Replaces `{baseDir}` placeholders in the body with the actual directory;
2. Appends a Runtime Hint telling the model the skill files are at `/workspace/skills/<id>/`, how to run scripts with `bash`, and how to exchange input/output files via `sandbox_put_artifact` / `sandbox_get_artifact`.

Execution flow:

```
User request ──▶ System prompt (skill name + description + /workspace/skills/<id>, metadata only)
                  │  Model decides the skill is needed
                  ▼
           view_text_file(SKILL.md)     ← that one file from object storage + {baseDir} + Runtime Hint
                  │  Builds the command per the manual
                  ▼
           bash("cd /workspace/skills/<id> && python scripts/foo.py …")
                  │  Runs in the sandbox (skill dir is a read-only object-storage mount)
                  ▼
           sandbox_get_artifact(output path) → downloadable by the user
```

### How skill files reach the sandbox

Skills are published to object storage when they are written; sandboxes have no loading step.

- **OpenSandbox (Docker, K8s CSI, K8s sidecar):** skills use the same mount grants as spaces
  (`core/workspace/sandbox/spaces/mounts.py::skill_grants`): the shared prefix is mounted read-only at `/workspace/.skills/shared`
  and the user's private prefix at `/workspace/.skills/own`. `/workspace/skills` is a plain directory of links
  `<id> -> /workspace/.skills/{shared|own}/<id>`. Before each command the digest of the visible skill set
  (cached per capability revision, plus one Redis read) is compared; only an added or removed skill, or an
  ownership change, runs a tiny relink script. An edited skill is current through the mount: nothing runs
  and no file is transferred. Skill mounts cache file metadata for 30 seconds (Docker via the controller options, K8s sidecar
  in `docker/space-mount.py`), saving an object-storage round trip per open: reading 2000 small files fell from about
  20 s to about 1.5 s. Space mounts still cache nothing. The grants change on upgrade, so existing sandboxes are rebuilt once by the existing logic.
- **K8s sidecar** injection now accepts read-only mounts of the `{PREFIX}/skills/` prefix at
  `/workspace/.skills/(shared|own)` (`deploy_kit/kubernetes/space_mounts.py`); redeploy the OpenSandbox server image.
- **Sandboxes without mounts** (Script Runner, Cube, K8s `sync` mode, API-key sandboxes) use local folders:
  shared skills in `$STORAGE_PATH/sandbox_skills`, private ones in `sandbox_skills_u/<user_id>`, the user view linking
  to shared skills. `store/local.py::materialize_local` compares each folder's fingerprint with one small query,
  fetches only changed skills from object storage and prunes deleted ones; Script Runner calls it before every
  execution, Cube and K8s `sync` before delivery.
- Desktop local mode keeps using the capability store's revision publication and views.

After a skill is deleted, loses dependency readiness or changes owner, its old copy is removed from object storage
after the commit and the mounts and links stop offering it. A disabled skill keeps its published copy and link (as Docker
deployments always did), because an explicitly selected disabled skill must still work; it is not listed in the prompt.
A skill that cannot be published safely (invalid paths) is logged as `skill_store_publish_invalid` and its previous
copy is withdrawn, without affecting other skills.

### Progressive Plugin Loading

Installed plugins' components (skills + MCP tools) **no longer enter every request wholesale**: during main-chat assembly the plugin's skill lines and tool JSON Schemas are removed from the context, the system prompt keeps only a one-line "plugin directory" entry (slug + description), and a `load_plugin` tool is registered. When the model decides a user request matches a plugin's description it calls `load_plugin` to activate it — only then are its MCP servers connected and its skills registered, becoming usable from the next step. This flattens the TTFT growth that installing many plugins used to cause.

Key points:

- **Sticky per chat**: activation is persisted in the session metadata (`chat_sessions.metadata.activated_plugins`); subsequent turns of the same chat assemble the plugin normally with no re-activation. Explicitly invoking a plugin (`/` slash, `+` menu) counts as activation.
- **Byte-stable directory**: the directory is sorted by slug and independent of activation state; with provider-side prefix caching an activation pays for a cache rebuild only on the activation turn and the following one, after which the prefix is stable again.
- **Scope**: main-chat assembly and sub-agents. A sub-agent's bound plugins are deferred the same way, but activation lives only within that run and is never persisted (sub-agent runs are short-lived and isolated; writing under the parent chat's key would leak the activation into the main agent's assembly). Plugins pinned by a restricted chat mode stay eagerly loaded (a deliberate admin narrowing); plugins with stdio-transport MCP components are not deferred.
- **Kill switch**: set `PLUGIN_PROGRESSIVE_LOADING=false` to revert to eager assembly.

Implementation: `core/capabilities/plugins/progressive_loading/__init__.py` (deferral resolution / directory rendering / activation tool) plus the assembly hook in `core/agent/assembly/build.py`.

## The Skill Marketplace

The marketplace is an installable skill library with two sources — curated presets and community submissions — implemented in `features/marketplace/`.

### Browsing and installing

| Endpoint | Description |
|---|---|
| `GET /v1/marketplace/skills` | Marketplace listing (preset manifest + approved community skills, annotated with the current user's install state) |
| `GET /v1/marketplace/skills/{slug}` | Details (SKILL.md preview, declared required_secrets) |
| `POST /v1/marketplace/install` | User install → **private skill** |
| `POST /v1/admin/marketplace/install` | Admin install → **global skill** |

**Installing = creating an `AdminSkill` row**, fully reusing the existing admin-skill machinery:

- admin install: empty `owner_user_id` (available to everyone), skill id = the manifest's `entry_name`;
- user install: `owner_user_id` = current user, skill id suffixed with a user fingerprint (`compute_install_id`) for global uniqueness — multiple users can install the same marketplace skill, each with their own credentials.

The marketplace summary is card copy and does not replace a skill's user introduction. Publishing stores an explicitly authored user introduction separately; when it is empty or whitespace-only at install time, the Capability Center displays the `SKILL.md` body with frontmatter removed.

### Credentials: required_secrets → secrets.json

A `marketplace.json` may declare `required_secrets` (e.g. API keys for third-party search/image services). At install time the frontend collects the user's values and `_inject_secrets` writes them into a `secrets.json` inside **that install's** skill directory, appending a "credential configuration" section to the SKILL.md so scripts know where to read them. The marketplace directory itself **never stores any secret**.

### Community publishing: submit → review → publish/unpublish

Users can apply to publish their private skills (the `marketplace_submissions` table):

```
user   POST /v1/marketplace/submissions       ← snapshots the source skill's content
       GET  /v1/marketplace/submissions          (decoupled from later edits); injected
       DELETE /v1/marketplace/submissions/{id}    credential sections are stripped, and
                     │                            required_secrets travel in a sentinel
                     ▼                            file _required_secrets.json
admin  GET  /v1/admin/marketplace/submissions            (/config review console)
       POST /v1/admin/marketplace/submissions/{id}/approve → listed as source=community
       POST /v1/admin/marketplace/submissions/{id}/reject  → rejected; rejecting an
                                                             approved submission unpublishes it
```

Reviewers may correct the category (restricted to the 8 fixed values). The published snapshot is the **pre-injection** form — every installer supplies their own keys.

### Marketplace visibility scope (EE)

Items in the skill, plugin, and sub-agent marketplaces support scoped delivery: the default is `public` (visible to everyone), and admins can switch an individual item to `scoped` in the corresponding `/config` marketplace UI, whitelisting principals of three kinds — **roles / teams / users** — where matching any one grants visibility (union semantics). The scope only affects marketplace browsing and installation (list, detail, and install endpoints share the same filter); it never retroactively affects already-installed instances, and admins can always see everything.

```
admin  GET/PUT /v1/admin/marketplace/skills/{slug}/visibility          (skill marketplace)
       GET/PUT /v1/admin/plugins/market/{slug}/visibility              (plugin marketplace)
       GET/PUT /v1/admin/agent-marketplace/agents/{slug}/visibility    (sub-agent marketplace)
       GET     /v1/admin/visibility/principals    ← brief user/team/role lists (picker data source)
```

Storage: `marketplace_listing_states.visibility` (missing row = public) plus the `marketplace_visibility_grants` whitelist table; user-side resolution is centralized in `edition_ee/auth/marketplace_visibility.py` (roles include both direct assignments and team-default roles inherited via team membership).

## Admin skill management

The `/config` console's skill management maps to `api/routes/v1/admin_skills.py` (prefix `/v1/admin/skills`), covering the full lifecycle:

- **Create/edit**: hand-written SKILL.md (`POST /`, `PUT /{id}`) or **zip upload** of an entire package (`POST /upload`, auto-detects directory prefixes, base64-encodes binaries into the DB, 200 MB cap);
- **File-level management**: `GET/PUT/DELETE /{id}/files/{filename}` for inline editing of auxiliary files;
- **Operations**: toggle (`/{id}/toggle`), ordering, icons, fork, bulk export/import (cross-environment migration);
- **Dependency management**: `POST /{id}/rescan-deps` statically scans scripts for pip/apt dependencies via `core/capabilities/skills/deps/detector.py`, with `PUT /{id}/dependencies` for manual correction; the aggregated manifest feeds the sandbox image rebuild (see the admin dependency rebuild in the [sandbox module](sandbox.md)).

## Skill distillation (Enterprise EE)

The platform can **auto-distill candidate skills from past conversations**:

```
daily cron (default 02:30, DISTILL_CRON_EXPRESSION)
  → orchestration/workers/distillation_cron_scheduler.py
     scans yesterday's active chats (Redis day-lock against duplicate instances)
     → inserts distillation_runs
  → features/distillation/llm/skill.py
     trajectory pre-check → strict-JSON LLM distillation
     (model role 'skill_distiller', falling back to 'main_agent')
     → decision = new_skill / patch → writes admin_skill_drafts (with usage records)
  → admins review drafts in /config (features/distillation/api/admin_skill_drafts.py)
     approve → promoted to AdminSkill; reject / delete; manual trigger-daily-scan available
```

Thresholds, keywords and budgets are all overridable via `DISTILL_*` environment variables (`features/distillation/config.py`).

Budgets and limits count tokens: a daily cap `DISTILL_DAILY_MAX_TOKENS` (default 5,000,000) and a per persona-distillation job cap `DISTILL_PERSONA_JOB_MAX_TOKENS` (default 1,000,000). A cost is computed only when the distiller model has a unit price in Model Management (`model_pricing`, price per 1K tokens) and is recorded in that price's own currency; a model without a price records tokens only, and the UI shows usage instead of cost. Prices are never guessed from the model name. The distillation pipeline (`skill_distiller.py`, the scheduler) is **Enterprise EE**; the CE tree strips it, and the draft-review console only appears in the Enterprise Edition.

## User self-service skills (capability center)

Regular users (gated by the `can_add_skill` permission flag granted in the admin console) can create **private** skills visible only to themselves (`api/routes/v1/me_capabilities.py`):

| Endpoint | Description |
|---|---|
| `POST /v1/me/skills/upload` | Upload a skill zip (200 MB cap, same as the admin upload) |
| `POST /v1/me/skills` | Hand-written creation (SKILL.md content submitted directly) |
| `GET /v1/me/skills/{id}` | Fetch for editing |
| `PUT /v1/me/skills/{id}/icon` | Set an icon |
| `DELETE /v1/me/skills/{id}` | Delete |

Private skills land in the same `AdminSkill` table (`owner_user_id` = the user); at runtime `factory/selection/capabilities.py::_filter_skill_ids_for_user` guarantees they never leak to others. Once a private skill matures, the community-publishing flow above brings it to the marketplace.

## Desktop Local Files and Cloud Submission

Dual-mode desktop discovers valid skills at `<HUGAGENT_CAPS_ROOT>/skills/<folder>/SKILL.md`
and `<HUGAGENT_CAPS_ROOT>/skills/local/<folder>/SKILL.md`. They appear in the device
listing and capability cards. The visible skills page refreshes on focus and every 10 seconds.
Duplicate IDs never overwrite existing installations; invalid folders produce diagnostics.
These locations are in the capability store, not the execution workspace or runtime link directory.

Cards indicate unsubmitted files or local changes. Only explicit comparison contacts the cloud;
there is no automatic upload. All ordinary package files participate, including `query.json`,
logs and caches, without purpose-based filtering. Internal `.inventory.json` is store metadata,
not a user package file. Links, special files, unsafe paths and oversized packages are rejected.
Suspected sensitive content requires confirmation; existing cloud credential export protection remains.

Verified downloads and successful submissions capture the common baseline. Changes to different files
merge automatically. Same-file conflicts offer local, cloud, both with a new path, or manual text merging.
Older installations without a baseline conservatively require a choice. Submission rechecks both
versions and retains previous cloud versions and idempotency receipts instead of silently replacing
edits made during confirmation. Users without edit rights may create a private copy of their local
files; cloud self-service permissions still apply.

Saving files is distinct from activating cloud execution. New plugins, execution declaration changes,
and local stdio or credential-reference configurations are saved as inactive versions and do not bypass
existing installation or authorization rules. Valid skills and display-only metadata of existing plugins
can update through validation. Merged database connector configuration requires confirmation in the
local editor; it is not automatically written to the local database. Synchronization failures affect
only submission, never conversation or continued local editing.

## Source map

| Path | Description |
|---|---|
| `src/backend/core/capabilities/skills/skill_spec.py` | SKILL.md parsing, metadata / full-spec dataclasses |
| `src/backend/core/capabilities/skills/store/` | Skill publication, reads, metadata registration, unified writes, local folder sync |
| `src/backend/core/capabilities/skills/loading/loader.py` | Skill metadata and specs (plus capability-store publication on the desktop) |
| `src/backend/core/capabilities/skills/local_folders.py` | Local skill folders and user views |
| `src/backend/core/capabilities/skills/deps/detector.py` | Static pip/apt dependency detection for scripts |
| `src/backend/core/capabilities/skills/backends/` | filesystem / database / composite loading backends |
| `src/backend/core/agent/tools/reading/skill_tool.py` | Restricted view_text_file + {baseDir} substitution + Runtime Hint |
| `src/backend/extensions/skills/default/` | The 12 built-in skills (incl. the 10 OfficeCLI ones) |
| `src/backend/extensions/skills/marketplace/` | The 54 installable marketplace packages |
| `src/backend/features/marketplace/` | Marketplace listing / install / secret injection / submission review |
| `src/backend/features/marketplace/api/marketplace.py` | User-side marketplace API (browse/install/submit/withdraw) |
| `src/backend/features/marketplace/api/admin_marketplace.py` | Admin marketplace API (global install / submission review) |
| `src/backend/api/routes/v1/admin_skills.py` | Admin skill CRUD / zip / dependency management |
| `src/backend/features/distillation/api/admin_skill_drafts.py` | Distillation draft review (EE) |
| `src/backend/features/distillation/` | Skill distillation LLM pipeline (EE) |
| `src/backend/orchestration/workers/distillation_cron_scheduler.py` | Daily distillation scheduler (EE) |
| `src/backend/api/routes/v1/me_capabilities.py` | User self-service skill / private MCP API |

Related docs: [Sandbox execution](sandbox.md) · [MCP tool system](mcp-tools.md) · [Capability catalog](catalog.md) · [Admin console](admin-console.md) · [Editions & licensing](../editions/overview.md)

### Skill attachment path compatibility

Skill ZIP and individual attachment uploads normalize Windows separators to /. Archives with absolute paths, traversal, normalized name collisions, or file/directory conflicts are rejected. Existing database skills receive the same path normalization when published, without changing stored attachment content. Packages that cannot be published safely are logged as skill_store_publish_invalid and their previous copy is withdrawn, without affecting other skills. Administrators can correct and re-upload the affected package.
