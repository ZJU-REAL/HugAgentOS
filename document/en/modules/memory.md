# Memory System (mem0)

> Last updated: 2026-08-24

HugAgentOS ships with a **layered persistent memory system**. L2 uses [mem0](https://github.com/mem0ai/mem0) with Milvus, while L3 uses a local adapter that connects directly to Neo4j. When enabled, the agent remembers a user's identity, preferences, **how work is done here** (definitions, orderings, red lines), and stable entity relationships across sessions. Memory is organized into three layers by information stability (L1 profile / L2 procedures / L3 knowledge graph) — all three layers are Community Edition capabilities; only **memory auditing** (compliance trail) belongs to the commercial edition (Enterprise Edition, EE).

The whole system honors one core promise: **no memory I/O ever blocks the SSE hot path** — retrieval runs as a background task with a time budget, and writes go through a bounded post-response pipeline after the SSE stream closes (see the module docstring in `src/backend/core/memory/__init__.py`).

## Layer model

| Layer | Name | Storage | Injection point | Implementation |
|---|---|---|---|---|
| L1 | Profile | DB (bounded markdown, 1500-char default cap) | Frozen into context at session start | `core/memory/profile/service.py` |
| L2 | Procedures | Milvus vector store (collection `hugagent_memories`) | Top-K similarity retrieval at session start | `core/memory/vector/` (mem0 wrapper) |
| L3 | Graph | Neo4j (optional, `MEM0_GRAPH_ENABLED=true`) | Entity-aware on-demand retrieval | `core/memory/graph/store.py` (local Neo4j adapter) |
| — | Session working set | `chats.metadata.session_memory` | Within a single session | per-session task working set |
| — | Audit side channel (Enterprise Edition, EE) | DB table `memory_audit` | Side-recorded on every read/write | `core/memory/audit.py` |

## Data flow

```
User sends a message
  │
  ▼
api/routes/v1/chats/__init__.py
  · reads memory_enabled / memory_write_enabled from users_shadow.metadata
  · project chats read projects.metadata instead (team projects scope = "team:<team_id>")
  │
  ▼
core/agent/turn/main_turn.py
  ├─► open_session_memory()                ← session-scoped: when this chat already
  │     │                                     has a frozen block, **no search is issued**
  │     └─ first turn only: launch_memory_retrieval() background task, returns immediately
  │          └─ core/memory/recall/retrieve.retrieve_memories_structured()
  │               ├─ mem0.Memory.search() → Milvus vector search
  │               └─ core/memory/graph/store.py → optional Neo4j relation search
  │
  ├─► resolve_session_memory()             ← later turns replay the stored snapshot;
  │     │                                     only the first turn assembles a block
  │     · L1 profile: DB read, <20ms, always awaited
  │     · L2 procedures: awaits the retrieval task within a 600ms budget
  │       (MEMORY_RETRIEVAL_BUDGET_MS); timeout shields the background task,
  │       skips this injection, and leaves completion state observable
  │     · stores the block on ChatSession.metadata once the read actually landed;
  │       a timed-out or degraded read is not stored, so the next turn retries
  │       rather than freezing an accidental blank for the whole chat
  │
  ├─► inject_session_blocks()              ← session-constant blocks (identity +
  │                                           frozen memory) prepended to
  │                                           session_messages as user-role messages
  │     (user rather than system: models like Qwen require system only at index 0,
  │      and keeping these per-user bytes out of the system prompt leaves the system
  │      text, tool schemas and skill list a byte-identical shared prefix across
  │      users and chats. Both blocks are constant for the whole chat, so sitting
  │      ahead of the history never moves the prefix-cache boundary between turns)
  │
  ▼  … agent streams its response over SSE …
  │
  ▼  after SSE closes (the user never waits)
save_memories_background()
  └─ core/memory/writing/pipeline.schedule_post_response_tasks()
       · commits a MemoryOutbox pipeline row before returning
       · leased worker resumes pending/retry rows after restart; failures retry/quarantine
       · global semaphore caps worker concurrency (default 8)
       · current-turn classification + a bounded recent trajectory (up to 8 messages) → runs 0–5 extractors
       · failure → user-supplied method change → success is retained as a procedural candidate
       · each extractor has its own 30s timeout
       · sanitizer gate → write L1/L2/L3/session → audit side channel
```

The integration layer for retrieval and injection lives in `src/backend/core/agent/turn/memory/retrieval.py`. mem0's LLM / embedder / Milvus / reranker configuration is assembled in `src/backend/core/memory/vector/client.py`, while Neo4j graph reads and writes live in `src/backend/core/memory/graph/store.py`. Model configs are resolved from the DB roles `memory` / `embedding` first, falling back to environment variables.

## Write pipeline and extractors

Writes happen only when the user has explicitly enabled `memory_write_enabled` (first gate in `save_memories_background()`, second gate inside `schedule_post_response_tasks()`). Pipeline properties (`core/memory/writing/pipeline.py`):

- **Durable admission**: `schedule_post_response_tasks()` is synchronous and commits a database Outbox row before returning; the low-latency path only wakes the lifecycle-owned worker, while startup owns recovery;
- **Lease and idempotency**: Outbox states are `pending/processing/succeeded/retry/quarantined`; `message_id + layer + candidate_hash` deduplicates admission. L2/L3 persist the candidate id as an effect receipt. L2 recovery uses an exact Strong-consistency JSON receipt query instead of a capped `top_k` scan; database advisory lanes order external L2 effects per scope, and receipts from multiple rules in one candidate are merged locally. Crash replay therefore cannot append or reinforce twice; expired leases are reclaimable and failures use backoff;
- **Atomic checkpoints and settlement**: extracted candidates and every child job are checkpointed in one transaction, so pipeline replay does not call the extraction model again. The evolution-card summary and settlement Outbox acknowledgement also commit together, preventing a half-finished card that can later overwrite user edits;
- **One long-term write seam**: post-response writes, profile compaction, and interactive L1/L2 edits all commit Outbox rows before touching long-term storage;
- **Bounded concurrency**: a global `asyncio.Semaphore` (`MEMORY_BG_MAX_CONCURRENCY`, default 8);
- **Milvus circuit breaker**: after N consecutive failures (default 3) the breaker opens for 60 seconds; retrieval and write paths share the same `milvus_breaker`;
- **Extractor routing** (`core/memory/writing/router.py`): keyword cues keep short `identity` and `preference` statements from being missed, while substantive turns nominate both as well; `task` remains gated by explicit task cues; **`procedural` has no keyword gate** and runs on every substantive turn (user ≥ 8 chars, assistant ≥ 30 chars) — a convention is stated in whatever words the user happened to use, so a regex deciding "no procedure here" before the model reads the turn drops them silently and invisibly. An empty classification skips all LLM calls entirely.
- **Multi-turn correction retention** (`core/memory/writing/trajectory.py`): the post-response pipeline reads at most eight recent messages from the current chat. Both “explicit assistant failure → user method change → later success” and “assistant produced a result → user explicitly corrected the prior method → later success” deterministically retain the `procedural` candidate. The LLM gate cannot erase these result-verified lessons; if the general procedure extractor still returns empty, only this rare signal gets one focused failure-recovery extraction retry. Bare retries, assistant-only “lessons,” and suggestions without success evidence do not trigger it.
- **Gate failure is not approval**: explicit “remember” requests and verified corrections bypass the LLM judge. Other candidates retry on timeout or malformed output and become `quarantined` after the configured limit instead of failing open into broader writes.
- **Profile CAS and effect receipts**: each L1 commit increments `revision`; normal updates and compaction compare revisions, and a conflicting compaction reloads and recomputes from the newest profile instead of overwriting concurrent fields. The result of each Outbox effect is stored atomically with the profile, so crash recovery does not mutate it or call the compaction model twice.
- **L2 stores procedures, not facts**: a fact starts decaying the moment it is written, so remembering it makes the system confidently recall a stale number instead of looking the current one up. What survives repetition — and what a skill can be compiled from — is how work gets done. There is no fact extractor and no fallback path.
- **L3 stores stable relationships, not procedures**: its extractor accepts user-asserted or user-confirmed affiliation, responsibility, dependency, use, composition, alias, and classification relationships. Volatile measurements, status, news, and one-off instructions never enter the graph. Repeated observations reinforce the same edge by increasing `seen_count` and refreshing `last_seen_at` instead of creating duplicates.
- **Writes bypass mem0's own inference**: every write passes `infer=False`. By default mem0 re-judges the text with its generic fact-extraction prompt and can silently discard an already-distilled rule, which surfaces as "the write succeeded and stored nothing" — no error in the log, no entry on the card.

> mem0ai 2.x removed graph-store support from the open-source `Memory` class. The project no longer passes an ignored `graph_store` configuration to mem0; `core/memory/graph/store.py` uses the existing `neo4j` driver for L3 persistence, retrieval, exact-edge reinforcement, and deletion.

## Sanitizer gate

Everything destined for memory storage first passes through `core/memory/sanitizer.py::sanitize()`:

| Category | Behavior | Built-in rule examples |
|---|---|---|
| `CLASSIFIED_TERMS` | **Write rejected** (the whole entry is dropped) | 机密 / 秘密 / 绝密 / 内部资料 / Confidential / NDA, etc. |
| `REDACT_PATTERNS` | Replaced with `[REDACTED:<name>]` but still written | national ID, phone number, email, bank card, API keys, JWTs, official document numbers, customer IDs, intranet URLs |

Rules are runtime-extensible: the DB table `memory_sanitizer_rules` (ORM: `core/foundation/db/models/memory.py::MemorySanitizerRule`) supports adding / disabling rules with `rule_type` of `redact` / `classified` / `disable_redact` / `disable_classified`, behind a 5-minute TTL cache; admin changes take effect immediately via `invalidate_rules_cache()`. If the DB is unavailable the system falls back silently to the hardcoded rules.

## Memory auditing (Enterprise Edition, EE)

`core/memory/audit.py` side-records every L1/L2/L3/session read and write into the `memory_audit` table:

- Records actor, action (`read/write/update/delete/write_rejected/forget`), layer, workspace, chat, and confidentiality;
- **Raw content never lands in the audit table** — only a SHA256 `content_hash` is stored;
- Failures never propagate (auditing never blocks the hot path);
- Toggle: `MEMORY_AUDIT_ENABLED` (default `true`).

Per the [edition comparison](../editions/overview.md), memory auditing is a commercial feature flag (`edition_ee/licensing/features.py::Feature.MEMORY_AUDIT`). The audit query endpoint is `GET /v1/memories/audit` (filterable by action / layer).

## Memory management API

Route file: `src/backend/api/routes/v1/memories.py` (registered in the CE router table).

| Method | Path | Description |
|---|---|---|
| GET | `/v1/memories` | L2 procedure list; `?project_id=` filters by project workspace |
| PATCH | `/v1/memories/{id}` | Edit one L2 memory through the Outbox (id and metadata preserved; optional retry `operation_id`) |
| PATCH | `/v1/memories/profile/field` | Edit one L1 profile field through the Outbox (optional retry `operation_id`) |
| DELETE | `/v1/memories/profile/field` | Delete one L1 profile field |
| GET | `/v1/memories/profile` | L1 profile (full markdown + char cap) |
| GET | `/v1/memories/graph` | L3 relation list; supports `?project_id=` scope |
| DELETE | `/v1/memories/graph/{relation_id}` | Delete one L3 relation |
| GET | `/v1/memories/audit` | Audit records (Enterprise Edition, EE) |
| GET | `/v1/memories/settings` | Read user memory / reranker toggles |
| PATCH | `/v1/memories/settings` | Update toggles (persisted to `users_shadow.metadata`) |
| DELETE | `/v1/memories` | Clear all of the current user's L2 memories |
| DELETE | `/v1/memories/{id}` | Delete a single L2 memory |

## User toggles and scoping

Two independent toggles, both stored in `users_shadow.metadata` (ORM column `extra_data`):

| Toggle | Meaning | Default |
|---|---|---|
| `memory_enabled` | Persistent memory **read**: inject the frozen block at session start | `false` |
| `memory_write_enabled` | **Write**: extract and save memories after each conversation | `false` |

Project chats get their own scope: personal projects and the default workspace use the real `user_id`, while team projects use `scope_user_id = "team:<team_id>"` — all team members write into the same mem0 bucket for shared recall, with the real author preserved in `metadata.author_user_id` (see `core/agent/turn/memory/retrieval.py::save_memories_background` and `api/routes/v1/memories.py::list_memories`). Project-level toggles live in `projects.metadata` (`memory_enabled` / `memory_write_enabled`, defaulting to `true` inside a project); see [Projects & MySpace](./projects-myspace.md).

## Frontend memory center

- Entry point: the memory menu (`src/frontend/src/components/memory/MemoryMenu.tsx`), with two switches: "Write memory" and "Persistent memory";
- The "My layered memory" modal has three tabs — Profile L1 (full markdown), Procedures L2 (list with per-item edit/delete and clear-all, component `src/frontend/src/components/memory/FactsList.tsx`), and Graph L3 (shows a hint to configure `MEM0_GRAPH_ENABLED` + Neo4j when disabled);
- Project-scoped memory viewing: `src/frontend/src/components/projects/ProjectMemoryPane.tsx`;
- API client wrappers: `src/frontend/src/api.ts` (`getMemories` / `getMemoryProfile` / `getMemoryGraph` / `getMemorySettings`, etc.).

## Infrastructure

The vector and graph stores backing L2/L3 are started with the Docker Compose `mem0` profile (when disabled, the main app short-circuits all memory paths at zero cost):

```bash
docker-compose --profile mem0 up -d
```

| Service | Image | Role |
|---|---|---|
| milvus | `milvusdb/milvus:v2.5.4` (standalone) | L2 vector store |
| etcd | `quay.io/coreos/etcd:v3.5.5` | Milvus metadata |
| minio | `minio/minio` | Milvus object storage |
| neo4j | `neo4j:5.15-community` | L3 graph store (optional) |

See [Docker Compose deployment](../deployment/docker-compose.md).

## Environment variables

```bash
# Master switches
MEM0_ENABLED=true                 # default false; when false, all memory paths short-circuit
MEM0_GRAPH_ENABLED=false          # L3 graph (requires Neo4j)

# Embedding service (memory vectors)
MEM0_EMBED_URL=http://<embed-host>/v1
MEM0_EMBED_MODEL=qwen3_embedding_8b
MEM0_EMBED_API_KEY=sk-...
MEM0_EMBED_DIMS=                  # optional target width; empty = the model's native width (probed)

# LLM used for memory extraction (falls back to MODEL_URL / API_KEY / BASE_MODEL_NAME)
MEMORY_MODEL_NAME=...
MEMORY_MODEL_URL=...
MEMORY_API_KEY=...

# Stores
MILVUS_URL=http://milvus:19530
MILVUS_TOKEN=
NEO4J_URL=bolt://neo4j:7687
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=...

# Behavior tuning (all have sensible defaults)
MEMORY_LAYERED_ENABLED=true       # layered memory
MEMORY_AUDIT_ENABLED=true         # audit side channel (Enterprise Edition, EE)
MEMORY_RETRIEVAL_BUDGET_MS=600    # retrieval budget
MEMORY_BG_MAX_CONCURRENCY=8       # background write concurrency
MEMORY_OUTBOX_LEASE_SECONDS=120   # worker lease
MEMORY_OUTBOX_MAX_ATTEMPTS=5      # quarantine after this many attempts
MEMORY_OUTBOX_RETRY_BASE_SECONDS=5 # exponential-backoff base
MEMORY_OUTBOX_POLL_SECONDS=1      # worker poll interval
MEMORY_EXTRACT_TIMEOUT_S=30       # per-extractor timeout
MEMORY_PROFILE_MAX_CHARS=1500     # L1 profile char cap
MEMORY_BREAKER_THRESHOLD=3        # Milvus breaker threshold
MEMORY_BREAKER_COOLDOWN_S=60      # breaker cooldown

# Optional: retrieval reranking
RERANKER_URL=...
RERANKER_MODEL=...
RERANKER_API_KEY=...
```

See the [environment variable reference](../deployment/environment-variables.md) for the full list. Settings are defined in `src/backend/core/foundation/config/settings.py::MemorySettings`.

## Source map

| Path | Responsibility |
|---|---|
| `src/backend/core/memory/__init__.py` | Layered memory package entry and public API |
| `src/backend/core/memory/vector/client.py`, `src/backend/core/memory/recall/retrieve.py` | mem0 config and async wrappers (Milvus / reranker), plus L3 retrieval merge |
| `src/backend/core/memory/graph/store.py` | L3 Neo4j relation persistence, reinforcement, retrieval, and deletion |
| `src/backend/core/memory/profile/service.py` | L1 profile: get / patch / compact / delete |
| `src/backend/core/memory/profile/store.py` | L1 revision CAS and effect-receipt store |
| `src/backend/core/memory/outbox/__init__.py` | Durable admission, leases, retry/quarantine, extraction checkpoints, atomic settlement |
| `src/backend/core/memory/outbox/effect_lane.py` | Per-scope L2 ordering via PostgreSQL advisory locks / SQLite local locks |
| `src/backend/core/foundation/infra/concurrency/background.py` | Cancellation-safe bridge that waits for real threaded effects before lease release |
| `src/backend/core/memory/writing/pipeline.py` | Outbox admission seam, semaphore, Milvus circuit breaker |
| `src/backend/core/memory/writing/trajectory.py` | Bounded recent chat trajectory and failure → method change → success detection |
| `src/backend/core/memory/writing/extractors/` | identity / preference / task / procedural / graph extractors + router |
| `src/backend/core/memory/sanitizer.py` | Sanitizer gate (hardcoded + DB-managed rules) |
| `src/backend/core/memory/audit.py` | Audit side channel (Enterprise Edition, EE) |
| `src/backend/core/memory/context.py` | `MemoryContext` and workspace / layer resolution |
| `src/backend/core/agent/turn/memory/retrieval.py` | Retrieval launch, frozen-block assembly and injection, save delegation |
| `src/backend/core/agent/turn/main_turn.py` | Main orchestration: memory hook wiring |
| `src/backend/api/routes/v1/memories.py` | `/v1/memories` management API |
| `src/backend/core/foundation/db/models/memory.py` | `ProfileMemory`, `MemoryOutbox`, and `MemorySanitizerRule` ORM |
| `src/backend/edition_ee/db/models/memory.py` | `MemoryAudit` ORM (EE only) |
| `src/frontend/src/components/memory/MemoryMenu.tsx` | Memory switches and clear menu |
| `src/frontend/src/components/memory/FactsList.tsx` | L2 procedure list component (editable) |
| `docker-compose.yml` (`mem0` profile) | Milvus / etcd / MinIO / Neo4j |


### L2 expiry and mutation permissions

L2 stores expiry dates in memory metadata. Search, lists and duplicate matching hide an entry on its UTC expiry date. The background sweep later removes the stored row. Legacy entries still use `ttl_days` and their update timestamp. Text edits preserve the ID, workspace, expiry date and write receipt. Reinforcement extends expiry.

Single-entry edits and deletion authorize the actor against the stored scope. Team-project mutations require current edit permission. Durable replay rechecks permission. Expiry does not hide write receipts from crash recovery, preventing duplicate writes.
