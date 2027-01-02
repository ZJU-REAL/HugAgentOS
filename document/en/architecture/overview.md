# Architecture Overview

> Last updated: 2026-10-23

HugAgentOS is an open-source, self-hosted agent harness that runs as HugAgentOS Cloud (a fully containerized server) or HugAgentOS Local (on the desktop). A React single-page application provides the user experience, an async FastAPI service runs the backend, AgentScope 2.0's ReActAgent supplies the agent runtime, independent MCP (Model Context Protocol) processes expose tools, and pluggable sandbox providers isolate code execution. The platform ships in two editions — an open-source Community Edition (CE) and a commercial Enterprise Edition (EE) — built from a single codebase and separated by three runtime seams: the router registry, the table-creation boundary, and license feature gates (see [Editions](../editions/overview.md)).

This page describes the system from four angles: the layered architecture, the full lifecycle of one chat request, the container topology, and the key design decisions. For deeper dives, see [Backend Architecture](./backend.md), [Frontend Architecture](./frontend.md), and the [Data Model](./data-model.md).

## Technology Stack

| Layer | Technology |
|---|---|
| Frontend | React 19 + TypeScript + Vite + Ant Design + Zustand |
| Edge | Nginx (serves static assets, reverse-proxies `/api` to the backend) |
| Backend | Python + FastAPI + SQLAlchemy + Alembic |
| Agent runtime | AgentScope 2.0 (ReActAgent + Toolkit + middlewares) |
| Tool protocol | MCP (streamable-http, long-running processes in a dedicated `mcp` container) |
| Sandbox | OpenSandbox (CE / EE), CubeSandbox (Enterprise Edition, EE), script-runner lightweight sandbox |
| Data | PostgreSQL (production) / SQLite (dev), Redis, Milvus + Neo4j (optional memory components) |
| Storage | Local disk / S3 / Aliyun OSS (cloud storage is Enterprise Edition, EE) |

## Layered Architecture

```
┌────────────────────────────────────────────────────────────────────┐
│  Entry: web (React SPA) · desktop (Electron) · IM channels · API ·  │
│         schedules · heartbeats                                      │
└──────────────────────────────┬─────────────────────────────────────┘
                               │ HTTP / SSE (/api prefix)
┌──────────────────────────────▼─────────────────────────────────────┐
│  FastAPI (src/backend/api/)                                         │
│  Middleware: CORS · structured logging · error handling ·           │
│  edition router registry                                            │
└──────────────────────────────┬─────────────────────────────────────┘
                               │
┌──────────────────────────────▼─────────────────────────────────────┐
│  Run layer                                                          │
│  core/runs: persisted runs, database leases, startup reconciliation,│
│    tool effect intents and receipts                                 │
│  core/chat: run admission, chat worker, resume, steering,           │
│    compaction                                                       │
└──────────────────────────────┬─────────────────────────────────────┘
                               │
┌──────────────────────────────▼─────────────────────────────────────┐
│  Agent execution                                                    │
│  core/agent/turn: overall flow of a turn (main_turn), routing,      │
│    memory / evolution integration                                   │
│  core/agent: assembly, model and tool loop, tools, context, citations │
│  orchestration/: plans · loops (autonomous loop) · automations      │
│  personal_agent/: identity, task queue, scheduling, channels,       │
│    device links, workspace                                          │
└───────┬──────────────────────┬──────────────────────┬──────────────┘
        │ streamable-http      │ sandbox provider     │ SQL / vector
┌───────▼───────────┐ ┌────────▼──────────┐ ┌─────────▼─────────────┐
│ MCP tool pool     │ │ Sandbox and jobs  │ │ Data layer            │
│ mcp processes     │ │ OpenSandbox       │ │ PostgreSQL / SQLite   │
│ ports: _ports.py  │ │ script-runner     │ │ Redis · Milvus · Neo4j│
│ plugin tools      │ │ core/jobs         │ │ S3-compatible / local │
└───────────────────┘ └───────────────────┘ └───────────────────────┘
```

Dependencies point strictly downward: `api → features / orchestration / personal_agent → core`; `core` never depends on upper layers, and `integrations/` holds connectors to external systems such as DingTalk, Feishu and email. MCP servers are independent processes that talk to the backend exclusively over HTTP, so a crash on either side never takes down the other.

## Lifecycle of a Chat Request

The entry point is `POST /v1/agents/responses` (`src/backend/api/routes/v1/chats/__init__.py`), which returns `text/event-stream`.

### 1. Ingress and validation

1. Nginx forwards `/api/v1/agents/responses` to the backend.
2. `api/deps.py::get_current_user` resolves the session cookie or a personal API key; with neither, the request gets a 401.
3. Three read-only queries (capability resolution, user settings, session history) run in parallel via `asyncio.to_thread`, each with its own DB session.
4. The route validates sub-agent ownership and project mount permissions, persists the user message, and assembles the workflow context (`core/chat/context.py`).

### 2. Starting a Run (decoupled from HTTP)

`core/chat/worker/launch.py::start_run` registers the turn as a background Run (persisted to the `chat_runs` table), executed by a chat worker that holds a database lease; the HTTP response merely *follows* that Run:

- After a dropped connection or page refresh, the client calls `GET /v1/chats/stream/{run_id}?from=N` to resume from a given offset;
- While running, `POST /v1/chat-runs/{run_id}/steer` adds an instruction that applies at the next safe ReAct boundary;
- On startup, `core/chat/worker/recovery/orphan_runs.py::recover_orphan_runs` reconciles Runs whose lease has expired from their last committed safe point: recoverable ones continue, unrecoverable ones are closed explicitly.

### 3. Orchestration and agent execution

`core/agent/turn/main_turn.py::astream_chat_workflow` drives a single turn:

1. **Memory retrieval** — `core/agent/turn/memory/retrieval.py` reads the L1 profile / L2 vector memories (when enabled) and injects them as a system message;
2. **Agent construction** — `core/agent/assembly/build.py::create_agent_executor`: assembles the prompt (`prompts/prompt_runtime.py`, DB version pool first), filters MCP servers by catalog and per-user capabilities, registers built-in tools (Read/Write/Edit/Glob/Grep/bash/skill loading, see `core/agent/tools/`), then constructs the AgentScope Toolkit in one shot;
3. **Streaming execution** — `core/agent/loop/streaming/streaming_agent.py::StreamingAgent` wraps the ReActAgent and yields reasoning deltas, tool calls, and tool results as they happen;
4. **Citation extraction** — `core/agent/citations/` parses `[ref:tool_name-N]` markers out of tool results into citation items;
5. **Wrap-up** — the assistant message and tool-call logs are persisted, `core/memory/writing/pipeline.py` extracts memories asynchronously in the background (off the SSE hot path), and follow-up questions are generated by a separate endpoint (`core/chat/suggestions/followups.py`).

### 4. The SSE event stream

Each event is `data: {json}\n\n` with a `type` discriminator; the stream terminates with `data: [DONE]`:

| Event `type` | Meaning | Produced by |
|---|---|---|
| `content` (`event: ai_message`) | Body text delta | `chats.py::_stream_sse_response` |
| `thinking` | Extended-thinking delta | `core/chat/messages/tool_log.py::build_thinking_event` |
| `tool_call_start` | Tool invocation starts (stable ID + name) | `core/chat/messages/tool_log.py` |
| `tool_call_delta` | Batched incremental tool-argument JSON | `core/chat/messages/tool_log.py` |
| `tool_call` | Tool arguments are complete and execution is about to start | `core/chat/messages/tool_log.py` |
| `tool_result` | Tool execution result (with citations, artifact card payloads) | `core/chat/messages/tool_log.py` + `core/agent/turn/streaming/tool_payloads.py` |
| `tool_progress` | Progress reports from long-running tools | `chats.py` |
| `meta` | Trailing metadata: route, citation sources, artifact list, etc. | `core/agent/turn/main_turn.py` |
| `error` | Error event (immediately followed by `[DONE]`) | `chats.py` |

The frontend's `src/frontend/src/hooks/useStreaming.ts` dispatches on `type` and merges the start, deltas, completed call, and result in place into one tool card keyed by `tool_id`.

## Container Topology

`docker-compose.yml` defines every service, grouped by profile:

| Service | Container | Ports | Notes |
|---|---|---|---|
| `frontend` | hugagent-frontend | `3002:80` | Nginx: static assets + `/api` reverse proxy |
| `backend` | hugagent-backend | `3001` | FastAPI main service |
| `mcp` | hugagent-mcp | dedicated internal ports | Built-in MCP servers as long-running streamable-http processes (data warehouse and industry tools are EE) |
| `postgres` | hugagent-postgres | `5432` | Primary database |
| `redis` | hugagent-redis | `6379` | Sessions / caching |
| `script-runner` (profile `script_runner`) | hugagent-script-runner | internal | Optional lightweight script-execution sidecar (no DB/secret access) |
| `opensandbox` + `opensandbox-config-init` (profile `opensandbox`) | hugagent-opensandbox | internal | Default sandbox: persistent sessions and snapshot recovery (mutually exclusive with script-runner) |
| `etcd` / `minio` / `milvus` (profile `mem0`) | hugagent-etcd etc. | internal | L2 vector-memory infrastructure |
| `neo4j` (profile `mem0`) | hugagent-neo4j | `7474/7687` | L3 graph memory (optional) |
| `personal-agent-opensandbox` (profile `personal-agent`, `docker/personal-agent/compose.personal-agent.yml`) | — | internal | Dedicated controller for Personal Agent permanent computers |

All services share the `hugagent-network` network; named volumes such as `postgres_data` persist across rebuilds. See [Docker Compose deployment](../deployment/docker-compose.md) for details.

## Key Design Decisions

### Catalog as the single source of truth

`src/backend/core/foundation/config/catalog.json` is the sole authority for capability switches, with four kinds of entries: `skills` / `agents` / `mcp` / `kb`. `core/capabilities/catalog/` exposes `is_enabled(kind, id)` / `get_enabled_ids(kind)`, gating everything from MCP tool loading and skill registration to routing decisions; admin toggles are stored as overrides in the `catalog_overrides` table layered on top of the file (`core/capabilities/catalog/loader.py`). Adding a capability to the catalog makes it visible to both the frontend capability center and the agent factory — no orchestration changes required. See [Capability Catalog](../modules/catalog.md).

### Unified response envelope

Every v1 endpoint returns `{ code, message, data, trace_id, timestamp }`, produced exclusively by `success_response` / `error_response` / `paginated_response` in `core/foundation/infra/responses.py`; SSE endpoints are uniformly wrapped by `sse_response` (which sets the standard proxy-buffering-disabled headers). The frontend's `api.ts::unwrapData` unwraps the envelope; the error-code scheme is documented in [Error Codes](../api/error-codes.md).

### Prompts live in the database

System prompts are no longer hardcoded: the version pool is stored row by row in the `prompt_pool_versions` / `prompt_pool_active` / `prompt_pool_kinds` tables (each save writes only its own version row, and a stale save is merged automatically by part and line), managed by `core/agent/prompt_pool/versions.py` (CRUD, activation, first-boot seeding). At assembly time, `prompts/prompt_runtime.py` degrades through three levels — active DB version → file fallback under `prompts/prompt_text/default/system/` → a minimal hardcoded fallback — guaranteeing a non-empty prompt. Operators can canary-switch prompt versions from the admin console without a release. See [Prompt System](../modules/prompts.md).

### MCP tools as independent processes

Each tool is a standalone MCP server under `src/backend/extensions/mcp_servers/<name>/`, all running inside the dedicated `mcp` container as long-lived streamable-http listeners (the port table in `extensions/mcp_servers/_ports.py` is the single source of truth). The backend connects through the run-owned native client in `core/agent/mcp/lifetime.py`. Benefits: a tool crash never affects the main process, document editing and export have moved into sandbox skills, and the tool tier can scale independently. The industry tool `ai_chain_information_mcp` depends on intranet data sources and belongs to the Enterprise Edition (EE). See [MCP Tools](../modules/mcp-tools.md).

### Runs decoupled from connections and processes

Streaming chats are tied neither to the HTTP connection nor to a particular process: run state and per-step context are persisted, workers claim execution through database leases, and a stale executor can no longer commit results or call tools; when a process dies, another worker takes over. Tool calls record an intent and complete only with a receipt (`core/runs/tool_effects/`); recovery replays only calls proven not to have taken effect, and external operations with an unknown outcome go to the user for confirmation. Automation, Plan Mode, the autonomous loop and Personal Agent reuse the same run machinery.

### One codebase, two editions

The commercial main repository carries the full code; the Community Edition is derived by `scripts/build_ce.py` according to `ce/manifest.yaml` (exclude `edition_ee` implementations + text transforms + CE overlays). Runtime boundaries include the router registry `api/routes/v1/__init__.py`, the table-creation boundary `edition_ee/db/edition_tables.py` (CE never registers the 20 EE-only tables), EE's `edition_ee/licensing/` package versus CE's fixed edition middleware, and policy seams such as site visibility. See [Editions](../editions/overview.md).

## Related Source

| Topic | Path |
|---|---|
| FastAPI app and startup hooks | `src/backend/api/app.py` |
| Streaming chat entry point | `src/backend/api/routes/v1/chats/__init__.py` |
| Run executor | `src/backend/core/chat/worker/` |
| Streaming orchestration | `src/backend/core/agent/turn/main_turn.py` |
| Agent factory | `src/backend/core/agent/assembly/build.py` |
| MCP config and ports | `src/backend/core/foundation/config/mcp_config.py`, `src/backend/extensions/mcp_servers/_ports.py` |
| Capability catalog | `src/backend/core/foundation/config/catalog.json`, `src/backend/core/capabilities/catalog/` |
| Runs, leases and recovery | `src/backend/core/runs/`, `src/backend/core/chat/worker/recovery/orphan_runs.py` |
| Response envelope | `src/backend/core/foundation/infra/responses.py` |
| Prompt assembly | `src/backend/prompts/prompt_runtime.py` |
| CE/EE seams | `src/backend/api/routes/v1/__init__.py`, `src/backend/edition_ee/db/edition_tables.py`, `src/backend/api/middleware/edition.py`, `src/backend/edition_ee/licensing/` |
| Container orchestration | `docker-compose.yml` |
