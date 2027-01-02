# Backend Architecture

> Last updated: 2026-12-31

The backend in `src/backend/` is a layered FastAPI application. The API layer handles the protocol and sign-in, the kernel `core/` holds conversations, agents and execution, product features are modules installed on the kernel, and MCP tools and script execution run as separate processes. This page covers the layout first, then the packages a conversation passes through.

## Top-Level Layout

```
src/backend/
├── api/             # FastAPI app, middleware, general routes, startup steps
├── core/            # Kernel: conversations, agents, execution, capabilities, files, infrastructure
├── orchestration/   # Execution beyond a normal chat: plan mode, autonomous loops, automations, periodic work
├── features/        # Installable product modules: knowledge, marketplace, workbench, sites, automation, desktop
├── integrations/    # External systems: IM channels, DingTalk, Feishu, email
├── personal_agent/  # Personal Agent module
├── edition_ee/      # Enterprise Edition: routes, License, teams and roles, its own tables
├── extensions/      # Bundled resources: skills, agents, plugins, MCP servers
├── prompts/         # Prompt assembly and file fallbacks
├── hugagent_cli/    # Command-line client
├── alembic/         # Database migrations
└── tests/
```

Dependencies point one way: `api → orchestration → core`. `features`, `integrations` and `personal_agent` also depend only downwards on `core`. `core` does not import them: at startup each module registers what it offers with `core/foundation/harness/registry` from its own `extension.py`, and registers nothing when it is switched off.

## The 11 Folders of core/

Listed from low to high. A module-level import may only point to a lower row; `scripts/check_layers.py` checks this.

| Folder | Responsibility |
|---|---|
| `foundation/` | The base, see the next section |
| `models/` | Model providers, selection and calls; embeddings, reranking and image understanding |
| `workspace/` | `files/` artifacts, My Space files and object storage; `projects/`; `sandbox/`; `site_content/` branding and page settings |
| `memory/` | Layered memory: profile, vector and graph, with recall and writing |
| `capabilities/` | Installation, catalog and versions of skills, MCP, plugins and sub-agents; `plugin_resources/` runs the processes plugins bring along |
| `evolution/` | Shared contracts and evidence for improving skills and prompts from use |
| `agent/` | The agent: assembly, the model and tool loop, context, built-in tools, citations, sub-agents |
| `runs/` · `jobs/` | Leases, event log, recovery and the tool-effect ledger of one execution; background jobs in the sandbox |
| `chat/` | Conversations, messages, admission, modes, compaction, and the worker that executes a turn in the background |
| `agent/turn/` | The overall flow of one chat turn. It drives everything above, so it is a layer of its own at the top |

Two short guides sit beside the code: [`core/README.md`](../../../src/backend/core/README.md) and `core/agent/README.md`.

### foundation — the base

| Folder | Responsibility and entry points |
|---|---|
| `config/` | `settings.py` reads the environment once at startup; `store/` reads the system configuration saved in the console (cached for 30 seconds); `catalog.json` seeds the capability catalog; `mcp_config.py` builds MCP server addresses |
| `infra/` | Response envelope `responses.py`, `exceptions.py`, `logging.py`, `redis.py`, short-lived shared keys `ephemeral.py`, cross-process wake-ups `change_signal.py`; `concurrency/` for background tasks and leader election; `local_runtime/` for the sidecars of a desktop install |
| `db/` | `engine.py` engine and sessions, `threads.py` runs database work in threads, `models/`, `repository/`, `revisions/` cross-process change counters, `upgrades/`. See [Data Model](./data-model.md) |
| `harness/` | Hooks, events, usage and execution manifests, independent of the agent framework; `registry/` is where modules plug in |
| `auth/` | `backend.py` resolves the current user, `capabilities.py` the capability flags; `accounts/` local accounts, `login/` sessions, Bearer tokens and one-time tickets, `scoped_access/` API keys and public chats |
| `observability/` | Call logs, sandbox audits, and the event and usage ledgers written to the database |

### Sandbox

`core/workspace/sandbox/` is grouped by responsibility. `protocol.py` and `factory.py` define the interface and pick the driver; `providers/` holds the drivers (`script_runner` and `opensandbox`; CubeSandbox belongs to the Enterprise Edition (EE)); `runner/` is the separate execution service, and Docker and desktop share the entry point `core.workspace.sandbox.runner.server:app`; the rest covers processes, sessions, mounts, permissions and OS isolation. `runner` loads no backend configuration and connects to no database; the backend calls it over HTTP only.

## The Packages a Conversation Passes Through

```
POST /v1/agents/responses                 api/routes/v1/agent_responses.py
  → core/chat/admission                   check the request and permissions, save the user message, record the run
  → core/chat/worker                      claim the run in the background (lease from core/runs), save while generating
    → core/agent/turn                     the overall flow of the turn, starting at main_turn.py
      → preparation                       resolve mode and target, assemble the input
        → core/agent/assembly             build the agent: capabilities → tools and MCP → prompts → model
      → memory                            recall memory
      → streaming                         drive core/agent/loop: call the model, run tools, call the model again
      → wrap_up                           hand over to memory and evolution
  → core/runs/events                      event log
  → SSE output                            api/transports/run_sse.py
```

The HTTP connection only follows along. After a refresh or a lost connection the frontend resumes from the event log with `GET /v1/chats/stream/{run_id}`; after a process dies, another worker takes over through the lease. Event types and resume details are in [Chat and Agent Orchestration](../modules/chat.md).

Execution that is not a normal chat lives in `orchestration/`: `plans/` for plan mode, `loops/` for autonomous loops, `automations/` for scheduled tasks and `workers/` for periodic work and recovery. They use the same run records and leases.

## api/ — the API Layer

`api/app.py` assembles the application: it registers host capabilities, mounts routes from the registries, then loads the feature modules. The startup steps are one table in `api/lifecycle.py`. Some must finish before the port opens (tables, seed data, recovery of interrupted runs), the rest continue in the background. With several worker processes, steps that may exist only once run in the leader.

- **Middleware** in `api/middleware/`: CORS, request logs, the error envelope, the scope check of resource-bound API keys, the edition check.
- **Dependencies** in `api/deps.py`: console authorization and similar. The current user comes from `core/foundation/auth/backend.py`.
- **Route registries**: general routes are in `CE_ROUTERS` in `api/routes/v1/__init__.py`, Enterprise routes in `EE_ROUTERS` in `edition_ee/routes/registry.py`, which also carry License capabilities. The order in the table is the order of registration. A feature module keeps its routes in its own `api/` folder and lists them in the same tables; modules that can be switched off register theirs in `extension.py`.

## extensions/mcp_servers/ and Separate Processes

Each MCP server is a package under `extensions/mcp_servers/` that listens over streamable-http. `registry.py` records where a server is installed and how it is exposed, `_ports.py` is the port table and `_launcher.py` starts them. Space files are served by `space_files_mcp/`; in hybrid mode access goes through the desktop capability gateway, and changes use the common approval flow. See [Space file mounts](../deployment/space-files.md).

Script execution is the `runner` in its own container: child processes are resource-limited and have no access to the database, Redis or API keys.

## prompts/ — Prompt Assembly

`prompt_runtime.py` takes, in order, the version activated in the database, the file under `prompt_text/`, and a minimal built-in text, so a prompt is never empty. Creating and activating versions happens in `core/agent/prompt_pool/`. See [Prompt System](../modules/prompts.md).

## Layering Principles

1. The API layer handles the protocol only: validate parameters, check permissions, wrap responses. It holds no business rules.
2. A service lives with the domain it belongs to, and routes do not query the ORM directly.
3. Async code holds no database session: each piece of database work is a synchronous function run in a thread with `run_in_session`.
4. MCP servers, script execution and sandboxes are separate processes that talk to the backend by protocol only, so a crash stays contained.
5. Edition differences are kept in seam files (`edition.py`, the route registries, `edition_ee/db/edition_tables.py`); business code contains no edition checks.

## Source Map

| Topic | Path |
|---|---|
| Application entry and startup steps | `src/backend/api/app.py`, `src/backend/api/lifecycle.py` |
| Route registries | `src/backend/api/routes/v1/__init__.py`, `src/backend/edition_ee/routes/registry.py` |
| Kernel guide | `src/backend/core/README.md` |
| One chat turn | `src/backend/core/agent/turn/main_turn.py` |
| Agent assembly | `src/backend/core/agent/assembly/build.py` |
| Background execution and resume | `src/backend/core/chat/worker/`, `src/backend/core/runs/` |
| Capability catalog | `src/backend/core/capabilities/catalog/` |
| Sandbox protocol | `src/backend/core/workspace/sandbox/protocol.py` |
| Memory writing | `src/backend/core/memory/writing/pipeline.py` |
| Feature module list | `src/backend/features/installed.py` |
| MCP registry and ports | `src/backend/extensions/mcp_servers/registry.py`, `src/backend/extensions/mcp_servers/_ports.py` |
| Edition and License | `src/backend/api/middleware/edition.py`, `src/backend/edition_ee/licensing/` |
