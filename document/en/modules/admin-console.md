# Admin Consoles

> Last updated: 2026-08-25

HugAgentOS has **a single management entry**, `/config`, which hosts both content operations (feature updates, problem review, skills, knowledge bases, and sub-agents — "what users see and use") and system administration (model / MCP / prompt configuration, users & permissions, monitoring & billing, security audit, license):

| Entry | Frontend | Credential |
|---|---|---|
| `/config` console | `src/frontend/src/ConfigApp.tsx` | `CONFIG_TOKEN`, or a signed-in user with the `can_system_config` capability (implied by `super_admin`) |

Entry routing happens in `src/frontend/src/main.tsx`: based on the `window.location.pathname` prefix it renders `ConfigApp` (`/config`), `ApiDocApp` (`/api-docs`), or the main app. Every backend management route authenticates with `require_config`; see [Authentication & Permissions](auth.md).

> Upgrade note: the former `/admin` operations console, `ADMIN_TOKEN`, and the `can_content_manage` capability have been removed. A database migration converts existing `can_content_manage` grants (users, roles, teams) into `can_system_config`; deployments that never set `EMAIL_SECRET_KEY` must handle the encryption key before upgrading — see [Environment Variables](../deployment/environment-variables.md).

The CE/EE assignment of backend admin routes has one composed source of truth — `src/backend/api/routes/v1/__init__.py` plus `src/backend/edition_ee/routes/registry.py`: the CE-derived tree **physically omits** EE route files (first line of defense), and EE deployments are additionally guarded by license features (`content_admin` / `billing` / `audit` / `multi_tenancy` / `system_config`) via `edition_ee/licensing/deps.py::requires_feature` (second line of defense). Each group below is labeled accordingly.

## Content operations panels

The eleven content operations panels (components in `src/frontend/src/components/admin/`):

| Panel | Component | Backend routes |
|---|---|---|
| Feature updates | `UpdatesEditor` | `content.py` (`docs_updates` content block) |
| Problem review | `FeedbackManager` | `edition_ee/routes/feedbacks.py`, `admin_feedbacks.py` |
| Skill management | `SkillsEditor` | `admin_skills.py` |
| Plugin management | `PluginsEditor` | `admin_plugins.py` |
| Pending drafts | `SkillDraftsPanel` | `admin_skill_drafts.py` |
| Sandbox dependencies | `SandboxDepsManager` | `admin_sandbox.py` |
| Knowledge base management | `KnowledgeBaseManager` | `admin_kb.py` |
| Prompt hub | `PromptHubEditor` | `content.py` (`prompt_hub` content block) |
| Sub-agents | `AdminAgentManager` | `admin_agents.py` |
| User manual | `ManualEditor` | `content.py` (manual PDF upload) |

## System configuration panels

`ConfigApp.tsx` organizes five menu groups in a left-hand sidebar (components in `src/frontend/src/components/config/` plus reused ones from `components/admin/`):

| Group | Panels | Backend routes |
|---|---|---|
| Basic configuration | System config / page config / app config / model management / connectors / database tools / prompt management | `service_configs.py`, `content.py`, `models.py`, `admin_mcp_servers.py`, `data_sources.py`, `db_metadata.py`, `prompt_management.py` |
| Users & permissions | User management / team management / invite codes | `config_users.py`, `config_teams.py`, `config_invites.py` |
| Data monitoring | User call logs / token billing / user chat history / tool, sub-agent & skill call logs | `admin_usage_logs.py`, `admin_billing.py`, `admin_chat_history.py`, `admin_logs.py` |
| Security | Sandbox management / audit logs / system health | `config_security.py` |
| Licensing | License | `config_license.py` |

> A naming caveat: route files like `admin_mcp_servers` and `admin_billing` are named `admin_*` but, like every other management route, their auth dependency is `require_config`, and their panels render under `/config` — the file-name prefix is historical.

Page Configuration also owns the homepage's first-screen content. Administrators can edit both greeting lines, enable or disable the transparent brand mark and set its image URL, enable or disable suggested questions, and maintain the question pool one item per line (the homepage shows three at a time with a batch refresh control). The homepage defaults to a warm off-white canvas and a modern Chinese sans-serif stack. Administrator-managed homepage shortcut cards have been retired — suggested questions are now the single first-screen entry point, while plugins can still contribute homepage entries through `ui.contributes.shortcuts`, which appear and disappear with the plugin.

### Suggested questions generated from each user's recent conversations

With `page_config.homepage.ai_suggestions` on (off by default), a job at 04:45 every night generates 6–9 personal suggested questions for each user who had a conversation in the last 7 days. They appear on that user's homepage; users without personal questions keep the pool maintained by the administrator. The switch is read when the job fires, and the job also does nothing while `show_suggestions` is off.

- **What is read**: titles and the user's own messages from their 10 most recent cloud conversations. Deleted or archived chats, scheduled tasks, channel-bot chats, API and public-link chats, and team chats in which another member has taken part are left out. Conversations executed on a user's desktop stay on that machine and are not used.
- **Storage and access**: questions live only in `users_shadow.metadata.home_suggestions`, never in `page_config`, which is readable without login. Users read their own through `GET /v1/home-suggestions`. Only the administrator decides whether the feature is on; users have no switch.
- **Failures**: when generation fails or yields nothing usable, the previous questions stay; one user's failure does not affect the others.
- **Environment variables**: `HOME_SUGGESTIONS_ENABLED`, `HOME_SUGGESTIONS_CRON`, `HOME_SUGGESTIONS_TZ`, `HOME_SUGGESTIONS_MAX_USERS`; see [Environment variables](../deployment/environment-variables.md).

To generate for one user by hand (ignores the admin switch), run inside the backend container:

```bash
python -c "import asyncio; from core.chat.suggestions.home import generate_for_user; print(asyncio.run(generate_for_user('<user_id>')))"
```

The community edition ships the endpoints and the job but has no page-configuration console, so the switch stays off there.

## Backend admin route groups

### Skill management (admin_skills / admin_skill_drafts) (Enterprise Edition: content_admin)

`/v1/admin/skills` (`api/routes/v1/admin_skills.py`, `CONFIG_TOKEN`): full skill lifecycle — CRUD, zip upload, enable/disable, ordering, icons, dependency scan and editing, per-file read/write/delete inside a skill, forking built-in skills, import/export. Skills are stored in the `admin_skills` table; see [Agent Skills](agent-skills.md).

`/v1/admin/skill-drafts` (`features/distillation/api/admin_skill_drafts.py`, `CONFIG_TOKEN`): review of auto-distilled skill drafts — list / count / detail, edit-then-approve, reject, delete, plus a manual trigger for the daily distillation scan.

### Marketplace review (admin_marketplace) (Enterprise Edition: content_admin)

`/v1/admin/marketplace` (`features/marketplace/api/admin_marketplace.py`, `CONFIG_TOKEN`) does two things:

1. **Install marketplace skills globally**: browse the marketplace listing (flagging "already installed globally"); installed skills have an empty owner, are available to everyone, and remain editable under Skill Management.
2. **Review user listing submissions**: submission list (filterable by status), detail (with SKILL.md preview), approve (publish, installable by all), reject / unpublish.

### User feedback and review (Enterprise Edition: content_admin)

Signed-in users open "Problem Feedback" from the lower-left `?` menu and submit a category, severity, title, detailed description, and up to eight screenshots. Images can be selected, dragged in, or pasted. User endpoints live under `/v1/feedbacks`; screenshots can be removed before submission and are retained as evidence afterward.

The "Problem Review" panel under `/config` uses `/v1/admin/feedbacks` for paginated filtering, details, rejection, approval, and failed-publication retry. An administrator first binds an `owner/repository` and a GitHub fine-grained PAT with Issues write access. The token stays server-side and reads expose only a masked hint. Approval creates a structured GitHub Issue with Problem Description, Feedback Details, and Screenshots sections, then records the repository, Issue number, and URL. Remote failures remain `approved + failed` for retry, while an idempotency marker prevents a timeout retry from creating a duplicate Issue. Screenshots belong to the reporter, so administrators read them through `GET /v1/admin/feedbacks/{feedback_id}/screenshots/{file_id}`; the screenshot links in an Issue point there too and open only for someone signed in to the platform with console access.

The binding is normally maintained in this panel. `FEEDBACK_GITHUB_*` environment variables provide deployment fallbacks while the DB fields are empty; see [Environment Variables](../deployment/environment-variables.md).

### Prompt management (prompt_management, shared by CE and EE)

`/v1/admin/prompts` (`api/routes/v1/prompt_management.py`, `CONFIG_TOKEN`) operates on two layers:

- **Parts**: the system prompt as ordered `.md` segments — list / detail / save / delete / reorder / runtime preview. DB records override filesystem fallback files; deleting a DB record restores the file version.
- **Version pool**: multi-version management for the four prompt kinds (system / code_exec / distillation / plan_mode) — CRUD, activate, and seed from filesystem. Stored row by row in the `prompt_pool_versions` / `prompt_pool_active` / `prompt_pool_kinds` tables; a save writes only its own version row, and a stale save is merged automatically by part and line, and where both changed the same lines the later save wins while the other text is kept as a conflict-copy version; only creating a version whose id already exists returns 409.

Cross-environment snapshot endpoints `GET /v1/content/prompts/export` / `POST /v1/content/prompts/import` (`content.py`) require `CONFIG_TOKEN`. See [Prompt System](prompts.md).

### MCP management (admin_mcp_servers) (Enterprise Edition: content_admin)

`/v1/admin/mcp-servers` (`api/routes/v1/admin_mcp_servers.py`, `CONFIG_TOKEN`): MCP server configuration CRUD (stored in the `admin_mcp_servers` table), enable/disable, connectivity test, and connection pool reload. See [MCP Tools](mcp-tools.md).

### Database tools (data_sources / db_metadata) (Enterprise Edition: system_config)

`/v1/data-sources` and `/v1/db-meta` (`features/datasources/api/`, `CONFIG_TOKEN`): data source create/update/delete, connectivity tests and tool listing, plus governance of table/column metadata, value dictionaries and golden SQL. Supported types: MySQL, MariaDB, PostgreSQL, SQL Server, Oracle, SQLite and Elasticsearch. Each data source automatically becomes its own MCP connector (`db_<id>`, served by `database_mcp`): it is enabled and disabled with the data source and removed when the data source is deleted; there is no master switch. The read-only guard is on by default; turning it off adds `execute_write_sql` for that data source, which follows the user's tool-approval mode. A relational data source can also expose only selected tables under "Available tables" (`GET/PUT /v1/data-sources/{id}/tables`); by default every table is available. With a selection, the tools refuse other tables, system catalogs and cross-database names. See [MCP Tools](mcp-tools.md) for the tool suites and read-only rules.

### Sub-agents (admin_agents) (Enterprise Edition: content_admin)

`/v1/admin/agents` (`api/routes/v1/admin_agents.py`, `CONFIG_TOKEN`): admin-owned sub-agent CRUD (visible to all users), bindable-resource listing (available-resources), enable toggle, import/export.

The sub-agent status switch uses `PUT /v1/admin/agents/{agent_id}/toggle`. While the toggle and list refresh are in progress, the switch shows a loading state and prevents duplicate submissions for that agent, avoiding a second click reversing the change.

### Knowledge base management (admin_kb) (Enterprise Edition: content_admin)

`/v1/admin/kb` (`edition_ee/routes/admin_kb.py`, `CONFIG_TOKEN`): management of self-hosted **public knowledge bases** (`KBSpace.visibility == "public"`, owned by the system owner), mirroring the user-side `kb.py` — KB CRUD, AI-generated descriptions, document upload / listing / original-file preview (Office→PDF) / deletion / reindexing, chunk preview and per-chunk editing (content / tags / questions). Public KBs are visible to all users in the capability catalog and searchable. In Dify mode, Dify datasets are shown read-only and writes return 409. See [Knowledge Base](knowledge-base.md).

### Sandbox management (admin_sandbox + config_security/sandbox)

Two complementary panels:

- `/v1/admin/sandbox` (`features/sandbox_ops/api/admin_sandbox.py`, `CONFIG_TOKEN`, **Enterprise Edition: content_admin**): aggregated skill-dependency manifest preview, sandbox image rebuild trigger + container hot-swap, rebuild history and log queries.
- `/v1/config/security/sandbox/*` (`features/security_console/api/config_security.py`, `CONFIG_TOKEN`, **Enterprise Edition: system_config**): read-only security view — sandbox overview, running instances list / detail, snapshots, rebuild history, redacted configuration. Capabilities a provider cannot support (e.g. ScriptRunner cannot enumerate instances) return `code=42210`, which the frontend renders as disabled.

See [Sandbox](sandbox.md).

### Billing reports (admin_billing / admin_usage_logs) (Enterprise Edition: billing)

`/v1/admin/billing` (`api/routes/v1/admin_billing.py`, `CONFIG_TOKEN`): billing summary statistics, per-model pricing CRUD, billing detail CSV export.

`/v1/admin/usage-logs` (`api/routes/v1/admin_usage_logs.py`, `CONFIG_TOKEN`): the conversation log (one row per run: token usage, model, status), run counts by status with token totals, distinct model names. Tokens and model come from the recorded model calls, as in the task monitor; older runs without recorded calls keep the usage saved with them.

Desktop dual mode preserves each conversation's execution target for chat, plans, autonomous loops, continuation, and cancellation. Local tasks may use models through the cloud gateway. Devices synchronize read-only management copies in the background. Cloud `/config` uses one list per skill, agent, conversation, tool, and model log module, combining cloud records with received local records. Runtime labels distinguish Local and Cloud. Each list shares filtering, ordering, and pagination; there is no separate desktop list, task-source selector, or device-sync panel. Received records remain available while devices are offline. Runtime identifies task execution, not model hosting.

> Community Edition users can view their own token usage; organization-wide reports / pricing / cost export are Enterprise Edition.

### Logs & chat review (admin_logs / admin_chat_history) (Enterprise Edition: audit)

`/v1/admin/logs` (`api/routes/v1/admin_logs.py`, `CONFIG_TOKEN`): the observability log trio — tool calls, sub-agent calls, and skill calls, each with list / filters / summary / detail, plus `GET /trace/{trace_id}` to aggregate a full call chain by trace.

`/v1/admin/chat-history` (`api/routes/v1/admin_chat_history.py`, `CONFIG_TOKEN`): browse all users' chat sessions, message details (including tool-call results), user filtering, XLSX export of chat history.

There is also an API-oriented global audit query at `/v1/audit` (`api/routes/v1/audit.py`, **Enterprise Edition: audit**): audit log query / detail / CSV / JSON export / statistics; the "audit logs" panel under `/config` uses `config_security.py`'s `/v1/config/security/audit-logs*`.

### Content management (content.py) (Community Edition)

`/v1/content` (`api/routes/v1/content.py`) is one of the few admin route groups that stays in CE — branding, copy, and release notes belong to the open-source "rebrandable" experience:

| Endpoint | Credential | Description |
|---|---|---|
| `GET /docs`, `GET /docs/version` | public read | Frontend reads content blocks / lightweight version polling |
| `PUT /docs/{block_id}` | `CONFIG_TOKEN` | Write `docs_updates` (release-note timeline) and `prompt_hub` (prompt hub). `docs_capabilities` remains available only for old snapshots and stored-data compatibility; the current admin console has no editor for it, and the user interface doesn't render it. |
| `POST /manual/upload`, `GET /manual` | `CONFIG_TOKEN` for writes | User manual PDF |
| `PUT /app_config`, `PUT /page_config`, `POST /page_config/assets/upload` | `CONFIG_TOKEN` | App config / page branding and homepage content (logo, navigation, copy, suggested questions) |
| `GET/POST /docs/export|import`, `GET/POST /prompts/export|import` | admin credentials | Content / prompt snapshot migration |

### Users / teams / invites / security / license management

| Route group | File | Credential | Edition | Description |
|---|---|---|---|---|
| `/v1/config/users` | `config_users.py` | `CONFIG_TOKEN` | Enterprise Edition (multi_tenancy) | User list / detail / status, password reset, deletion, and feature permissions such as app visibility — see [Authentication & Permissions](auth.md) |
| `/v1/config/teams` | `config_teams.py` | `CONFIG_TOKEN` | Enterprise Edition (multi_tenancy) | Team CRUD, member add/remove, role assignment |
| `/v1/config/invites` | `config_invites.py` | `CONFIG_TOKEN` | Enterprise Edition (multi_tenancy) | Invite code batch generation / list / revoke / delete |
| `/v1/config/security` | `config_security.py` | `CONFIG_TOKEN` | Enterprise Edition (system_config) | Security console (read-only): sandbox, audit logs, system health snapshot |
| `/v1/config/license` | `config_license.py` | `CONFIG_TOKEN` | exempt from feature guard | View license status, upload & activate a new license — **must stay reachable even when the license is invalid**, otherwise the license could never be replaced; see [License](../editions/license.md) |
| `/v1/config/verify` | `config_verify.py` | `CONFIG_TOKEN` | exempt | Token validity check before console login |

### Service configs (service_configs) (Enterprise Edition: system_config)

`/v1/service-configs` (`api/routes/v1/service_configs.py`, `CONFIG_TOKEN`): the external service configuration center — list / batch update / connectivity test / import & export for the three groups knowledge_base, industry, and file_parser. Every endpoint is an administrative write or probe with no public reads, so the whole group is EE.

## CE / EE boundary summary

Aligned with chapter 4 of the productization plan and the route registry:

- **Community Edition (CE) keeps**: `content.py` content-block management (rebrandable), `models.py` model management, and login infrastructure (`auth.py` session endpoints, login page).
- **Enterprise Edition (EE)**: the full content management panels (feedback review / skills / plugins / drafts / marketplace / KB / sub-agents / prompts / MCP / sandbox dependencies, `content_admin`), the system configuration panels (service configs + security console, `system_config`), audit & chat review (`audit`), team billing & usage (`billing`), and users / teams / invite codes (`multi_tenancy`).
- `config_license`, `config_verify`, and `auth` are explicitly exempt from the license guard so the "402 → replace license" escape hatch is always reachable.

## Source map

| Topic | Path |
|---|---|
| Frontend entry routing | `src/frontend/src/main.tsx` |
| Console | `src/frontend/src/ConfigApp.tsx`, `src/frontend/src/components/config/`, `src/frontend/src/components/admin/` |
| Route registry (CE/EE single source of truth) | `src/backend/api/routes/v1/__init__.py` |
| Administrative credential dependencies | `src/backend/api/deps.py` |
| License features | `src/backend/edition_ee/licensing/features.py`, `src/backend/edition_ee/licensing/deps.py` |
| Skills / drafts / marketplace | `src/backend/api/routes/v1/admin_skills.py`, `admin_skill_drafts.py`, `admin_marketplace.py` |
| Feedback and GitHub publishing | `src/backend/edition_ee/routes/feedbacks.py`, `admin_feedbacks.py`, `edition_ee/services/feedback_service.py` |
| Prompts / MCP / sub-agents | `src/backend/api/routes/v1/prompt_management.py`, `admin_mcp_servers.py`, `admin_agents.py` |
| Knowledge base / sandbox | `src/backend/edition_ee/routes/admin_kb.py`, `src/backend/features/sandbox_ops/api/admin_sandbox.py` |
| Billing / usage / logs / chat review | `src/backend/api/routes/v1/admin_billing.py`, `admin_usage_logs.py`, `admin_logs.py`, `admin_chat_history.py` |
| Content management | `src/backend/api/routes/v1/content.py` |
| Users / teams / invites / license (EE) | `src/backend/edition_ee/routes/config_users.py`, `config_teams.py`, `config_invites.py`, `config_license.py` |
| Security | `src/backend/features/security_console/api/config_security.py` |
| Service configs | `src/backend/api/routes/v1/service_configs.py` |

Further reading: [Authentication & Permissions](auth.md) · [Prompt System](prompts.md) · [Editions & Licensing](../editions/overview.md)

## Export individual marketplace entries (EE)

In the skill, plugin, and agent marketplaces under `/config`, click **Export** on an entry to download its ZIP. Skill and agent detail views also provide this button. Administrators can export entries without installing them, including unlisted entries.

- Skill ZIPs contain `SKILL.md`, scripts, references, and binary attachments. Re-import them through skill upload.
- Plugin ZIPs preserve the original manifest, runtime, and resources. Skills removed from the marketplace are excluded. Re-import them through plugin upload.
- Agent ZIPs contain one Markdown file with YAML frontmatter. It preserves the system prompt, model parameters, welcome message, suggested questions, and capability references. Re-import it through agent import. Referenced skills, plugins, tools, and knowledge bases are not bundled as dependencies.

Exports read marketplace content and do not read installed-instance credentials. Credential files, environment files, caches, and symbolic links are excluded. Marketplace visibility and installation state do not transfer with the package. These download endpoints use the `/config` console authorization (`require_config`):

| Entry | GET endpoint |
| --- | --- |
| Skill | `/v1/admin/marketplace/skills/{slug}/export-zip` |
| Plugin | `/v1/admin/plugins/market/{slug}/export-zip` |
| Agent | `/v1/admin/agent-marketplace/agents/{slug}/export-zip` |

All three marketplaces support entry selection and selecting all filtered results. Individual export uses a compact download icon with an Export tooltip, next to Edit in the plugin marketplace. Export Selected downloads one ZIP containing independently importable entry ZIPs. A batch allows up to 100 entries and 100 MB of entry ZIP data. Endpoint: `POST /v1/admin/marketplace/export-zip`, body: `{kind: "skill" | "agent" | "plugin", slugs: string[]}`.

Delete Selected asks for confirmation of eligible entries. Preset entries are skipped. Only listings are removed; installed instances remain. Failures show entry names and reasons and retain selection for retry. Selection survives pagination and resets on search/category changes or reopening the marketplace.

The plugin marketplace selection count, Select All and bulk actions remain above the scrollable list. Only plugin entries scroll; the toolbar stays visible.

### Agent API call origin

User usage logs and tool call logs share one list with local, cloud, and API origins.
Both lists support origin filtering. The backend derives API origin from the authenticated
API key; clients cannot set it in the request body. Streaming and non-streaming agent
requests share the same logging path. Tool records retain their actual execution status,
owner, and conversation. Pagination and summary statistics use the selected origin
without copying records or counting tokens twice.

Historical agent-specific API calls with saved server admission records are recognized as API calls.
Older personal API-key calls without saved provenance cannot reliably be distinguished
from web calls and remain labeled cloud. New requests store origin per call, so an API
request does not relabel web calls in the same conversation. Model gateway requests
remain in gateway call logs; agent API requests do not enter those logs.
