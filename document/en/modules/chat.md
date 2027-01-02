# Chat & Agent Orchestration

> Last updated: September 9, 2026

The frontend shows “Working…” only while a new reply has no text, reasoning, or tool execution records. The label uses regular-weight 14px text, a gently breathing brand mark, and a text shimmer. Startup, inline reasoning, and execution headers share an 18px mark slot, 9px gap, and 28px minimum row height, without vertical entrance motion on handoff. Image processing uses its specific label; waits longer than 15 seconds show elapsed time. After output begins, pauses before further content or tool calls add no waiting text or timer.

Regular code blocks have an always-visible Copy button in the top right. It copies only the code text, preserving indentation and line breaks; during streaming it copies the content currently displayed. On success, the button shows a checkmark and Copied in the original button color for two seconds before resetting. Failures appear in the button as Copy failed, without a top-of-page notification.

Chat is the core pipeline of HugAgentOS: a user message travels through the FastAPI route, runtime-context assembly, and the streaming orchestrator, then an AgentScope 2.0 ReActAgent drives multi-turn "think → call tool → observe" loops whose events are pushed to the frontend in real time over SSE. This page walks the end-to-end flow as it exists in the code, then covers the citation system, plan mode, sub-agents, conversation summarization, chat sharing, context compression, and oversized-tool-result offloading.

> All orchestration code lives in `src/backend/orchestration/` (the legacy `routing/` package has been fully migrated there).

The home page, conversation page, and project panel share the message composer. Long text expands the editor up to its maximum height, then scrolls inside it. Shift+Enter, typing, and pasting keep the current line visible above the bottom toolbar. Editing earlier text follows the caret; manually scrolling to read preserves the scroll position.

The bottom composer toolbar stays on one line. When zooming or split panes leave insufficient space, all labeled controls collapse to icons and the send button stays visible. Hover for descriptions and click to use the existing controls. Labels return when space permits; no additional overflow menu is introduced. At extremely narrow widths, the tool icons scroll horizontally while the send button stays fixed and visible.

### Unsent drafts

Each conversation, new conversation, and project keeps its own unsent draft. Switching shows the destination draft; returning restores text, formatting, capability references, quoted follow-up questions, and attachments. Returning home, clicking “New conversation”, or clicking the conversation icon within the chat module restores the current unsent new-conversation draft. After sending it, entering again creates an empty draft.

The scheduled-task setup template is inserted only when its conversation is created. Editing or clearing it is preserved across navigation. In-flight uploads stay with their originating draft, including when a project draft becomes a new conversation on its first send. Drafts remain in the current page's memory and are cleared on refresh or logout.


## Messages and reasoning

User messages use rounded bubbles. Only newly sent messages play the entrance animation. History loading and returning to a conversation do not replay it. Message actions remain available on hover, keyboard focus, and touch devices.

Reasoning and tool calls appear in a collapsible execution card. Reasoning inside it keeps the timeline style. Click the card header or press Enter / Space while focused to expand or collapse it. Streaming updates preserve this choice.

Composer attachments use compact cards that retain filename extensions and omit the bottom file-type label. Failed uploads keep an inline error and a Retry action. Removing an attachment or switching drafts during an upload cannot place the result in another draft. Completed attachments retain preview and download actions. The document/image filter in My Space supports arrow keys, Home / End, and selected-state feedback.


## Uploaded attachment previews

Once an upload completes, click its attachment card above the composer or in a sent message to preview it in the right-hand Canvas; images display directly. Canvas uses the existing document viewers and offers a download fallback for unsupported formats. Uploading or failed files do not open a preview. The download icon on message attachments and the Canvas download button remain available.

## Navigation within a conversation

When tool results, prompts, or project resources occupy part of the workspace, the scroll viewport and turn navigation follow the actual chat content column. Fullscreen or narrow-screen Canvas overlays remove the hidden chat from keyboard focus and hide turn navigation; collapsing the panel restores focus to the chat toggle.

The chat scrollbar sits at the right edge of the conversation pane, with turn navigation beside it. Messages and the composer retain their existing dimensions and centered positions. A closed side panel reserves no Canvas space, and completing a reply does not change the layout.

The short marks on the right of the conversation represent loaded user turns. Hover or focus a mark to preview the question and answer; click to jump to that part of the same conversation. A longer, darker mark identifies the current turn. Arrow keys and Home / End move focus, Enter / Space jump, and Escape dismisses the preview. With reduced motion enabled, navigation jumps immediately.

Scroll within the rail to browse long conversations. Loading earlier messages by scrolling upward adds their turns to the rail. Switching conversations rebuilds navigation; empty conversations have no rail. Navigation follows the chat area when a side panel opens and supports dark mode and touch input.


## Create a chat branch

Enter `/fork` and choose “Create chat branch” to branch from the latest finished assistant reply. The branch icon below an assistant reply creates a branch through that reply, including all preceding history. The new chat defaults to “Original title · 分支” and shows a source banner with a link back to the original chat.

Messages receive independent IDs. Continuing, regenerating, or deleting branch history does not change the source chat. Tool calls and results, reasoning, references, and attachments are retained across the complete selected history, regardless of browser pagination. Attachments reference the original files; file contents, project files, and sandbox processes are not snapshotted. Running tasks, pending approvals, and queues are not transferred. Inherited plan and governance cards are read-only.

Only the chat owner can branch, and access to the source project must still be valid. A reply still being generated cannot be the branch boundary, but earlier finished replies remain available. Empty chats or chats without a finished reply explain why branching is unavailable. Desktop branches retain the source chat's local or cloud execution target. Repeated clicks during creation do not create duplicates, and a failed attempt reuses its request ID when retried.

Historical token usage is display-only: branching adds no model charges or call counts. Automatic evolution backfill also excludes copied history from new execution evidence.

API: `POST /v1/chats/{chat_id}/fork` accepts a required UUID `request_id`, optional `through_message_id` (inclusive assistant reply), and optional `title`. Omitting the boundary selects the latest finished assistant reply. HTTP 201 returns the new session, with source and boundary details in `metadata.fork`. Repeating the same request ID and parameters returns the existing branch; conflicting parameters return 409. The server copies history in one transaction and does not inherit compaction checkpoints, preventing an earlier branch from including summaries of later turns.

## End-to-end flow of one conversation

```
Browser ── POST /v1/agents/responses (stream=true) ──▶ api/routes/v1/agent_responses.py
   ▼
core/chat/admission/          check the main model, permissions and chat ownership, read user
   │                          capabilities and memory flags, save the message, record the ChatRun
   ▼
core/chat/worker/             a background task claims the ChatRun (decoupled from HTTP)
   │                          every event goes to Redis Stream jx:chat:run:{run_id}:events
   ▼
core/agent/turn/main_turn.py::astream_chat_workflow()
   │   ├─ memory/             non-blocking memory retrieval (background task + budget)
   │   ├─ preparation/        resolve mode, target and capabilities; load history to the token budget
   │   ├─ core/agent/assembly/build.py::create_agent_executor()
   │   │     capabilities → tools and MCP → system prompt → model → Agent
   │   ├─ streaming/          drives StreamingAgent from core/agent/loop/streaming/:
   │   │     consumes agent.reply_stream(), coalesces 25 event kinds, keeps tool-argument deltas
   │   └─ wrap_up/            finish the turn, hand over to memory and evolution
   ▼
api/transports/run_sse.py     follows the event log
       XRANGE replay + XREAD tail → data: {...}\n\n → browser
       (frontend parsing in src/frontend/src/hooks/chatStream/)
```

### Run decoupling and reconnect/resume

Every sent message creates a `ChatRun` and a background task (`core/chat/worker/`); events are written to a Redis Stream (`maxlen=5000`; the default TTL is the 7,200-second maximum human wait plus a 1,800-second recovery grace period). The HTTP connection is merely a *follower*, which enables:

| Capability | Endpoint |
|---|---|
| Start an agent response (JSON by default; SSE with `stream: true`) | `POST /v1/agents/responses` |
| Resume after refresh / disconnect | `GET /v1/chats/stream/{run_id}?from=N` |
| Probe for an in-flight run | `GET /v1/chats/{chat_id}/active-run` |
| Cancel a run (kills the background task) | `POST /v1/chat-runs/{run_id}/cancel` |
| Add an instruction at the next safe ReAct boundary | `POST /v1/chat-runs/{run_id}/steer` |
| Query durable queued-input state | `GET /v1/chat-runs/{run_id}/steers` |
| Withdraw an instruction that hasn't taken effect | `DELETE /v1/chat-runs/{run_id}/steer/{steer_id}` |

Defensive machinery: a `: heartbeat` SSE comment line every 15 silent seconds (keeps nginx `proxy_read_timeout` and other proxies from cutting the stream); an inactivity watchdog fails the run if the workflow produces no meaningful output for 600 s (`CHAT_RUN_INACTIVITY_TIMEOUT_SEC`); internal heartbeats keep that watchdog alive only while the backend registry contains a real pending human interaction; a periodic reaper collects over-age and quiet running runs; `recover_orphan_runs()` cleans up leftovers at startup.

### Continue after cancellation

Stopping a reply preserves the displayed answer, reasoning, and tool records. Reloaded history shows reasoning separately, including replies stopped before any answer text appeared. Sending “continue” starts a new turn with the previous answer text, recorded tool results, and an interruption marker.

Completed reasoning with a compatible origin is replayed through its native protocol. Reasoning with an unknown or incompatible origin remains available for history display and is excluded from assistant answer text. Incomplete reasoning is not replayed as a completed native block; displayed partial answer text remains available for continuation. History replay does not execute tools. Calls without recorded results retain an explicit unknown-outcome result.

### Model-initiated user questions

Regular top-level chats register `ask_user_question`. The model may use it only for a user preference, authorization decision, or material ambiguity that context and available tools cannot resolve, and should consolidate one decision point into one concise round. Turbo, plan execution, automation, sub-agent, and other unattended/non-top-level paths do not register it, so background work cannot wait indefinitely for a UI.

The model-facing contract matches deepseek-harness: `questions[]` contains `id`, `question`, optional `header`, optional label/description `options`, and `multi_select`. Options have no model-visible ID or `recommended` field; a recommended option goes first and appends `(Recommended)` to its label. A successful result is the compact `{"answers":[{"id":"scope","selected":["Current page (Recommended)"],"custom":"..."}]}` shape, where `selected` contains the original option labels. Private option IDs used by the browser answer API are transport details and never enter the model's tool schema or result.

Calling the tool suspends the current ReAct tool coroutine in place: it does not end the ChatRun or create a synthetic “continue” turn. On `user_question`, the frontend replaces the normal composer with a resident question composer supporting single-select, multi-select, recommended choices, custom text, paging, skip, and cancel. Answers use out-of-band endpoints. A successful POST, `user_question_resolved` SSE, or authoritative pending snapshot removes only the exact `request_id`, so duplicate clicks, concurrent browser tabs, and late responses are settled by the server's first-valid-claimant rule.

After refresh, disconnect, or chat switching, pending endpoints restore only requests that still exist in the backend registry, and the sidebar marks those chats as **Waiting for your answer**. `HUMAN_INTERACTION_MAX_WAIT_SECONDS=7200` controls the default maximum wait. Timeout, cancellation, or unavailable interaction is surfaced as a structured tool error (`ASK_TIMEOUT`, `ASK_CANCELLED`, or `NO_PROVIDER`); the system policy tells the model not to repeat the same question and to use a safe default when appropriate. Like the existing write-confirmation gate, the registry is currently process-local; a service restart fails the original ChatRun, and the client does not advertise the stale question as resumable.

### Mid-run follow-ups, Steer, and the stop shortcut

While a regular chat is generating, the composer continues accepting the next
message. Sending it creates a queued card above the composer. You can edit the
card from its more menu or delete it. If you don't select **Steer**, the client
sends the message as the next turn after the current answer finishes.

The home-page and in-conversation composers grow with multiline content, then scroll internally after reaching their visible height limit. Use `Shift+Enter` to insert a line break.

Queued input is database-authoritative: acceptance happens before Redis sends a
best-effort wake-up. Each chat gets a monotonic `steer_seq`; rows move through
`accepted`, `claimed`, `applied`, `cancelled`, or `superseded`, and expired
claim leases are redelivered. `delivery_mode=steer` injects the instruction at
the next safe ReAct boundary and confirms it with `steer_applied`. If the run
has already crossed its final safe boundary when the instruction is accepted,
the completion transaction atomically hands it to a successor run instead of
leaving it in `accepted`.
`delivery_mode=followUp` starts after the current run completes, while
`delivery_mode=nextRun` becomes the next independent run without modifying the
current context. Every successor-run handoff atomically commits the current
answer, queued user message, queue state, and next `ChatRun`. The status endpoint above lets
the client reconcile after refresh. Messages containing attachments, skills,
connectors, plugins, or sub-agents still wait and send normally. Pressing `Esc` cancels the
run for the chat visible on the current page.

### Tool permission presets

A permission chip sits next to the project selector in the composer toolbar. It has three presets, stored per user on the server (`users_shadow.metadata.tool_approval_mode`) and read/written through `GET/PUT /v1/tool-approval`:

| Preset | Stored value | Effect |
|---|---|---|
| Ask for approval (default) | `ask` | Unchanged behavior: writing files, touching the host, or running commands raises a confirmation bar first |
| Approve for me | `auto` | Ordinary writes and edits pass silently; **destructive operations** (`DESTRUCTIVE_OPS`) and commands the local policy tagged `danger:<category>` still stop and ask |
| Full access | `full` | No tool confirmation is ever raised |

The vocabulary is declared once in `core/agent/tools/permissions/` (`APPROVAL_ASK` / `APPROVAL_AUTO` / `APPROVAL_FULL`), travels with the chat context into `PermissionRuntime`, and is the single criterion every tool confirmation gate consults. No preset does more than skip the *asking* — a hard deny from the local security policy still denies. Whether a given call counts as dangerous is recovered by `core/workspace/sandbox/permissions/models.py::danger_categories()` from the `danger:` prefix in the verdict reasons, never by matching prose. Legacy stored values (`standard`, `readonly`) fall back to the most conservative preset, `ask`.

Trusted unattended entry points (channel bots, scheduled automation) take the `default_allow` branch and are unaffected by the preset.

**The desktop client uses this same preset and no longer stores one of its own.** The former host permission preset (strict / standard / full, persisted in `local_grants.json` and exposed at `/v1/local/approval-mode`) has been removed entirely. The local execution policy is now derived from this preset by `features/desktop/local/grants.policy_for_gate(approval_mode)`: `full` allows everything, while `ask` / `auto` follow the user's per-category dispositions and the built-in defaults. The OS file-sandbox contract is declared per preset the same way (`LOCAL_CONFINEMENT_BY_MODE`): `ask` / `auto` prefer confinement and degrade with a warning when no runner exists, `full` explicitly opts out, and an unreadable local security configuration falls back to the `FAIL_CLOSED_MODE` sentinel, which demands confinement. What the desktop still keeps — authorized folders and per-category danger dispositions (`/v1/local/grants`, `/v1/local/policy`) — governs *which folders may be touched*, a separate concern, still reachable from the bottom of the chip's menu.

### Agent construction highlights (core/agent/assembly/build.py)

`create_agent_executor()` is the shared factory for every mode (main chat, plan, batch, sub-agents, automation):

- **MCP tools**: after the three-layer filter of catalog + per-user overrides + request context (see [Capability Center](catalog.md)), stable servers reuse the process-level connection pool (`core/agent/mcp/`); per-request servers (e.g. `retrieve_dataset_content`, which needs per-request HTTP headers) are spawned fresh; the user's self-added private MCP servers are merged in with owner isolation.
- **Skills**: registered as AgentScope Agent Skills via `core/capabilities/skills/loading/loader.py`, with `view_text_file` allow-listed to read SKILL.md files (see [Agent Skills](agent-skills.md)).
- **File / sandbox tools**: `bash`, `sandbox_put_artifact`, `sandbox_get_artifact` are always registered; Read/Edit/Write/Glob/Grep/Delete/Move/mkdir plus the MySpace tools are gated by `CODE_CAPABILITY_ENABLED`. As in pi's coding agent, Edit/Write need no prior Read: Edit only requires `old_string` to match uniquely (retrying with trailing whitespace and smart quotes/dashes normalized when the exact match fails), and Edit/Write on the same file run one at a time.
- **Hooks** (`core/agent/loop/hooks/` connects AgentScope callbacks to the common hooks in `core/foundation/harness/hooks.py`): choose the model per chat_mode (see [Model Providers](model-providers.md)), inject uploaded and historical file context, inject follow-ups after tool results and before the next reasoning round, hint at pinning files to the workspace, and check the finish.
- **Context compression**: `CompactingAgent` routes the pre-turn, mid-turn, and post-turn trigger points through one persistent checkpoint engine and one Codex-style handoff prompt. `ContextConfig` remains only for tool-result limiting. Compaction uses the unified coordinator without a second framework summary fallback. Failure preserves the original context. If the final request still exceeds its budget, the run saves a checkpoint and pauses before calling the reply model.
- **Permissions**: every registered tool gets a native `PermissionRule(ALLOW)` seed, preserving AgentScope's built-in dangerous-operation checks (no blanket BYPASS).
- **Iteration caps**: main agent defaults to `max_iters=50`, isolated sub-agents to 10.

## SSE event types and payloads

`core/agent/loop/streaming/streaming_agent.py::StreamingAgent` coalesces AgentScope 2.0 `reply_stream` events into internal events. Tiny tool-argument fragments are batched at 256 characters or 50ms, keeping them visible without recreating an SSE event storm. `workflow.py` and `chats.py::_stream_sse_response` enrich them with chat-level fields before they hit the wire. Events as the frontend sees them:

| `type` | Meaning | Key fields |
|---|---|---|
| `thinking` | Reasoning (delta or stage hint) | `delta` / `message` |
| `content` | Answer text delta | `event: "ai_message"`, `delta`, `chat_id` |
| `tool_call_start` | Tool-call construction starts; the frontend opens one card by stable ID | `tool_name`, `tool_display_name`, `tool_id` |
| `tool_call_delta` | Incremental argument JSON appended to the same card | `tool_name`, `tool_id`, `arguments_delta` |
| `tool_call` | Arguments are complete and execution is about to start | `tool_name`, `tool_display_name`, `tool_args`, `tool_id`, plus `subagent_name` for sub-agent calls |
| `tool_result` | Tool invocation result | `tool_name`, `result`, `tool_id`, `status`, `citations[]` |
| `steer_applied` | A mid-run instruction entered the ReAct context | `steer_id`, `message`, `message_id`, `chat_id` |
| `queued_run_started` | A transactionally committed `followUp` / `nextRun`, or a `steer` that missed the final safe boundary, starts as a child and the frontend follows it immediately | `run_id`, `message_id`, `user_message_id`, `message`, `queue_id`, `steer_id`, `delivery_mode` |
| `subagent_event` | Child execution details nested under the parent `call_subagent` card | `parent_tool_id`, `sub_type`, `agent_name`, plus child tool or content fields |
| `tool_pending` | Waiting fallback when the provider exposes no parseable argument deltas | `reason` |
| `file_confirm` | A tool is suspended awaiting confirmation of a MySpace write | confirmation context; the tool resumes in place after an out-of-band `POST /v1/chats/{chat_id}/file-confirm` |
| `user_question` | `ask_user_question` is suspended awaiting the chat owner's answer | `request_id`, `questions[]`, `created_at`, `expires_at`, `chat_id` |
| `user_question_resolved` | The server settled an answer, cancellation, or timeout | `request_id`, `outcome`, `chat_id` |
| `context_usage` | Context snapshot for the latest primary-model call; the total is measured when the provider returns usage | `source`, `exact`, `prompt_tokens`, `completion_tokens`, `used_tokens`, `context_window`, `breakdown` |
| `compaction_notice` | A new context-compaction checkpoint was created after the previous turn | `chat_id`, `context_compaction` (coverage boundary and replacement-summary token count) |
| `meta` | End-of-turn metadata | `route`, `citations[]`, `sources`, `artifacts`, `workspace_files`, `warnings`, `is_markdown`, `message_id`, `usage`, `context_usage`, `compaction_pending` |
| `error` | Failure (mapped to a user-friendly message) | `error`, `chat_id` |
| `heartbeat` | Heartbeat (event-level; a `: heartbeat` comment line also exists) | — |

The stream terminates with `data: [DONE]`. Example frames:

```
data: {"type":"tool_call_start","tool_name":"internet_search","tool_display_name":"Web Search","tool_id":"call_abc"}

data: {"type":"tool_call_delta","tool_name":"internet_search","arguments_delta":"{\"query\":\"Beijing ","tool_id":"call_abc"}

data: {"type":"tool_call_delta","tool_name":"internet_search","arguments_delta":"IC industry\"}","tool_id":"call_abc"}

data: {"type":"tool_call","tool_name":"internet_search","tool_display_name":"Web Search","tool_args":{"query":"Beijing IC industry"},"tool_id":"call_abc"}

data: {"type":"tool_result","tool_name":"internet_search","result":{...},"tool_id":"call_abc","citations":[{"id":"e1","title":"...","url":"...","snippet":"...","source_type":"internet","item_index":0}]}

data: {"type":"content","event":"ai_message","delta":"Based on the search results…","chat_id":"chat_x"}

data: {"type":"context_usage","source":"provider","exact":true,"prompt_tokens":1234,"completion_tokens":456,"used_tokens":1690,"context_window":128000,"breakdown":{...}}

data: {"type":"meta","route":"main","citations":[...],"usage":{"prompt_tokens":3700,"completion_tokens":900,"total_tokens":4600,"llm_call_count":3},"context_usage":{"source":"provider","exact":true,"prompt_tokens":1234,"completion_tokens":456,"used_tokens":1690,...},"message_id":"msg_..."}

data: [DONE]
```

After `meta`, `core/chat/worker/` persists the assistant message, backfills artifacts,
and launches a background follow-up-question generator
(`core/chat/suggestions/followups.py`; results land in the message's
`extra_data.follow_up_questions` and are fetched through
`GET /v1/chats/{chat_id}/messages/{message_id}/followups`).

`usage` is cumulative billing data across all model calls in the turn.
The context gauge instead consumes `context_usage`: `prompt_tokens +
completion_tokens` for the latest primary-model call. It never divides
cumulative ReAct billing by the context window. When the provider returns
usage, the `source=provider` headline is authoritative; category values come
from the final backend request manifest and are reconciled to that measured
total. Only providers without usage fall back to `backend_estimate`. The
frontend excludes display-only sub-agent `subSteps`, historical reasoning,
and fixed system reserves. An unsent draft or staged file has not reached a
model yet, so it is added only as an explicitly labelled local estimate. The
snapshot is persisted with the assistant message and is also available from
`GET /v1/chats/{chat_id}/context-usage`.

Reasoning travels only on its own channel: the OpenAI-compatible
`reasoning_content` or `reasoning` field and Responses reasoning items become separate thinking
blocks at runtime (project code recognizes these fields only in `core/models/thinking/reasoning_fields.py`; history is handed back on the field probed into the model configuration, see [Model Providers](model-providers.md)), stream as `thinking` events (dropped when thinking is off; how thinking is turned off on the wire is the control probed per model, see [Model Providers](model-providers.md)) and
are stored in the `thinking` column. `content` holds only the answer; neither the
backend nor the frontend parses `<think>` tags in it. The frontend places reasoning and tool
calls in one process area and renders all visible body text as one continuous
Markdown block. History rendering doesn't split the body at character offsets.

The model's history is stored separately from the display projection. Besides
the `content` / `thinking` / `tool_calls` display columns, an assistant message
carries `model_steps`: every model response (its reasoning, text and tool-call
blocks verbatim) and every tool result as it entered the context, in the order
they happened. The next turn rebuilds the model context from that column, so
reasoning always stays paired with the tool call it produced; when the user
stops a turn, calls that never returned are recorded as interrupted, and replay
never yields half a step. Rows written before the column existed are rebuilt
from the streamed order in `metadata.segments`; rows with neither are replayed
as one labelled digest rather than a guessed pairing.

The context budget selects whole steps — one model response plus its tool
results. Reasoning is counted on its own but never truncated or dropped by
itself; under pressure, tool outputs of older steps are pruned first, then
whole steps are cut from the oldest end. The steps of the turn in progress are
protected: if they alone do not fit, the assembly manifest reports
`over_budget` instead of silently rewriting anything.

Each canonical tool-result step is persisted before its display event, independently of UI filtering. Plan updates remain in the plan card, while their real tool results are preserved for later turns. If result persistence fails after a retry, the run stops before announcing tool completion. Replay closes missing results at their original call boundary, using recorded results when available and explicit unknown-outcome placeholders otherwise; it does not rewrite stored history. On replay across providers or models, the formatter checks the reasoning origin provider, model, and protocol. Compatible reasoning retains its structure and signature; readable reasoning from incompatible or unknown origins becomes explicitly labeled historical reference text, rather than native reasoning state for the target model. Reasoning attributed to the current Anthropic model fails explicitly if its signature is missing.

## Citation system (Evidence Anchors)

Citations make every fact in the answer traceable back to a specific tool result. Numbering authority belongs to a single backend source of truth — the model only **copies** ids, never computes them. The chain has four segments:

1. **Anchor allocation & injection (backend hook)**: `core/agent/loop/hooks/` hooks AgentScope 2.0's `on_acting` and, before a tool result reaches the model, calls `core/agent/citations/hook.py` to extract → allocate → inject: each citable item gets a session-monotonic anchor id (`e1`, `e2`, … — unique across tools, calls, and turns; a new turn continues from the max anchor found in the chat's persisted messages), and `"cite_id": "e7"` is written into the result JSON in place (plain-text results get a trailing `[cite_id: e7]` line). **The allocator is bound to the agent instance** (`attach_allocator()` / `resolve_allocator()`), which is how the orchestrator and the middleware share one counter; the ContextVar is only a fallback for sub-agent chains, because `astream_chat_workflow` is an async generator whose context does not reach the task the agent actually runs in. Extraction degrades through four layers: tool-declared `__citations__` → the tool spec registry (`TOOL_SPECS` config: list paths + CN/EN field aliases) → a generic heuristic (unique dict-array field) → the whole result as one anchor. Operational tools (file writes, pin, etc. — `SKIP_TOOLS`) pass through untouched. Any exception passes the original result through — citations degrade, the conversation never breaks.
2. **Prompt contract**: the system prompt (fallback file `prompts/prompt_text/default/system/40_format.system.md`; the active DB version is authoritative at runtime) needs only one tool-count-independent rule: copy the `cite_id` annotated in the result verbatim into `[anchor text](cite:e7)` (or `[来源](cite:e7)` at sentence end); never self-number.
3. **Orchestration consumption**: each `tool_result` event calls `collect_citation_dicts()`, which fetches `CitationItem`s (`id` / `tool_name` / `tool_id` / `title` / `url` / `snippet` / `source_type` / `item_index`) from the allocator registry keyed by `tool_id`; when no allocator is installed (legacy replay paths) it falls back to the old offset extraction in `core/agent/citations/`. `source_type` values: CE ships `internet`, `knowledge_base`, and `database`; industry citation types such as `industry_news`, `ai_news`, `chain_info`, and `company_profile` are added by the Enterprise Edition (EE).
4. **Frontend rendering**: citations ride on `tool_result` and `meta` events and are persisted with the message (what is persisted is the annotated result, so replay/share shows the same numbering as generation). `components/citation/CitationMarkdownBlock.tsx` recognizes three marker forms in parallel — `[anchor text](cite:eN)` (rendered as a text link with a hover source card), `[[eN]]` (obsidian-style tolerance), and the legacy `[ref:tool_name-N]` (historical messages, rendered as a superscript badge). Tool cards show a matching `cite_id` chip on each item (`jx-tr-citeTag`), and tools without a dedicated renderer fall back to a generic list-card renderer.

**Tool development convention**: a tool (in-house or MCP) that wants precise citation granularity should return a `__citations__` field in its JSON — `[{"title": "...", "url": "...", "snippet": "...", "source_type": "..."}, …]`, entries ordered to match the result body; the middleware adopts it verbatim and injects `cite_id` in place. Tools without the field fall back to registry config or heuristics — at worst the whole result becomes one anchor, so **every tool is citable by default**. See the citation-declaration section in [MCP tools](mcp-tools.md).

## Cross-chat References

Within one conversation the model only sees the current context. Cross-chat references add the missing path back into earlier conversations: one capability plus three entry points.

**Capability: two read-only tools.** `list_related_chats` lists referenceable past conversations (only same-project ones when the chat is mounted on a project, otherwise the user's most recent chats), returning title, last-active time and message count. `read_chat` reads one conversation: `mode="full"` pages through the raw messages (per-message and per-call character budgets apply — follow the returned `next_offset` to page), `mode="digest"` produces a summary of the whole conversation, `mode="card"` returns just the card. Scope is pinned by the `user_id` captured at registration and every access goes through `ChatService.get_session_with_access` — a fabricated chat_id still cannot reach another user's conversation.

**Entry 1: the model looks it up.** When the user says "that thing last time" or "what we discussed before", the model calls `list_related_chats` to locate the conversation, then `read_chat` to read it.

**Entry 2: the `/` panel.** Typing `/` in the composer shows a "Referenced chats" group alongside skills and plugins; typing further searches titles and message bodies (`GET /v1/chats/referencable`).

**Entry 3: drag a chat from the sidebar into the composer.** Sidebar chat rows carry an extra `application/x-hugagent-chat` drag type; the composer routes by type — that type means "reference this chat", files still mean "attach", and the sidebar's own reordering drag matches neither.

**How a reference reaches the model**: the request uploads only the referenced chat IDs (`referenced_chats`); title, time and overview are re-resolved by the backend under the current user's permissions, so nothing the client sends is trusted. The backend renders the cards into a block prepended to the user message (ahead of the follow-up quote) that explicitly says to call `read_chat` for detail. **Cards are injected, not transcripts** — a long conversation runs to tens of thousands of characters and would crowd out the current topic. Card overviews come from, in order: a cached model summary → the context-compaction checkpoint summary → an excerpt of the first question and last answer. None of the three calls a model, so referencing never slows down sending.

Cards are persisted with the message (`metadata.referenced_chats`) and history replay renders that same snapshot, so what the model sees before and after a refresh is identical; regenerate and edit-resend reuse it too. A model-written summary is produced only when `read_chat(mode="digest")` is explicitly called, then cached on the referenced conversation until it receives new messages.

## Plan Mode

Plan Mode splits complex tasks into "generate plan → user reviews/edits → execute step by step", implemented in `orchestration/plans/`:

- **Generate** (`astream_generate_plan` / `POST /v1/plans/generate`): a "bare LLM" agent (`disable_tools=True`) produces a structured JSON plan. System-prompt resolution: active `plan_mode` version in the prompt pool → legacy `system/90_plan_mode` part → fallback file `prompts/prompt_text/plan_mode/plan_mode.system.md` → hardcoded minimal prompt.
- **Execute** (`astream_execute_plan` / `POST /v1/plans/{plan_id}/execute`): each step gets its own agent, executed sequentially, with step-level MCP/skill/sub-agent bindings and cancellation (`is_run_cancelled` polling); execution also goes through ChatRun + Redis Stream, so it survives disconnects.
- **Frontend presentation and title**: manual Plan Mode keeps plan previews and execution progress in the in-conversation plan card. In regular chats, the model's `update_plan` checklist shows inside the latest reply, above that reply's tool calls (`components/chat/AgentPlanCard.tsx`); it is a plain, always-open list of steps. Neither the composer nor the run monitor rail shows the plan any more. The model creates the checklist with `steps` alongside its first tool call of the turn and advances it with `advance` (`done`/`start` for out-of-order steps; resend `steps` to change the plan), then calls `wrap_up` once before the final answer to close it (`not_done` lists unfinished steps); the backend resolves these deltas into the full checklist before emitting `plan_update`, so the frontend is unchanged. If a turn goes too long without a plan (≥3 tool calls or ≥60 seconds), the harness injects one `<system-reminder>` nudge. The rail's "Capability Bindings" card lists the skills, plugins and connectors the user picked for the latest turn, followed by those the agent loaded or called in it; reading a catalog skill's `SKILL.md` through `Bash`, `Read` or the personal agent's file and skill reads also counts as loading it. A model-generated conversation title is requested as soon as the preview is ready, with a first-task title used as the temporary fallback.
- **History is separate from the active mode**: the chat's `planChat` marker and `plan_snapshot` only preserve its sidebar classification and historical plan cards; an independent per-chat composer state decides whether the next message uses Plan Mode. Turning Plan Mode off keeps prior plans and reports visible, while later requests (for example, generating a presentation from a report) run as ordinary chat and stay that way after refresh or re-entry.
- **Model role**: plan mode prefers the `plan_agent` role and falls back to `main_agent` (role selection in `factory/runtime/model_selection.py`).

## Sub-agents

Native image tools return images as separate media blocks. Main agents and sub-agents share text-only tool-result truncation: image base64 does not consume the text allowance or enter text offload files. Text pruning in the canonical context also preserves image blocks. Image read-size limits and overall context capacity protection remain in effect.

Sub-agent call rows in the main conversation show identity, status, and the details link without a running timer or completed duration. Timing remains available in the execution details panel. Rows use the same arrow styling as ordinary tools: the arrow sits next to the name and appears only on hover or keyboard focus.

The regular main-chat harness always provides three platform defaults. They
are not `UserAgent` rows, use reserved IDs, and cannot be shadowed by a
user-created agent:

| ID | Role | Conversation context | Project workspace | Capability boundary |
|---|---|---|---|---|
| `builtin.explorer` | Explorer | Independent brief; no parent history | Shared; read-only by prompt | Inherits the parent's effective capabilities, including Bash, without new grants; the prompt limits them to reading |
| `builtin.worker` | Worker | Full parent conversation history | Shared, writable | Inherits this run's parent skills, MCPs, and KBs; grants nothing new |
| `builtin.reviewer` | Reviewer | Independent brief; no producer history | Shared; read-only by prompt | Inherits the parent's effective capabilities, including Bash, without new grants; may run checks that change no state, such as tests; returns `pass / revise / escalate` |

All three roles receive the same tools. The read-only rule for Explorer and
Reviewer lives in their prompts and is not enforced by removing tools: both can
still call Write, Edit and Bash, so neither role is a security boundary.

All three appear directly in the user-facing **Sub-agents** page with a
**Built-in** badge and start enabled for every user. Each user can toggle them
independently; the disabled set is persisted in
`users_shadow.metadata.disabled_builtin_subagent_ids`, so it follows the
account across browsers. A disabled role remains in the library and in the `@`
picker, labelled **Disabled · this turn only**. It is absent from the main
agent's initial context and autonomous routing table, and is added temporarily
only when the user explicitly selects it with `@` or a strict invocation
command. Its prompt
is shown read-only on the detail page instead of as an editable Config prompt
tab. The detail page lists their available capabilities as all the skills,
connectors and plugins you have enabled, instead of presenting dynamic
inheritance as “not bound.”

Context and workspace sharing are separate dimensions: Explorer and Reviewer
can inspect current files without being anchored by the parent conversation or
implementation trace, while Worker needs the complete user constraints and
prior decisions. The main agent's dynamic routing table lists only capabilities
that are enabled for the current run. A skill,
MCP server, knowledge base, or native tool that the parent disabled, lacks
permission to use, or lost during runtime filtering is neither advertised nor
delegated to a platform default. None of the three may delegate further. There
is deliberately no built-in planner because the regular main agent already
maintains plans via `update_plan`, avoiding “plans inside plans.” At runtime,
their prompts remain the independent `explorer / worker / reviewer` parts of
the `subagents` prompt-pool kind. That kind stays in backend storage and
migration snapshots for compatibility;
`extensions/agents/default/<role>/system.md` is only the seed and failure fallback.

In addition, user-created sub-agents (`edition_ee/routes/agents.py`, DB table `UserAgent`)
can carry their own system prompt, MCP, skill, plugin, and knowledge base
bindings, plus model parameters such as provider, temperature, `max_tokens`,
and `max_iters`. When you create or edit a sub-agent, the resource picker
supports these sources:

- Installed skills and plugins.
- The skill and plugin marketplaces. After installation, the resource is bound
  to the current sub-agent automatically. Resources that require credentials
  still use the existing credential form and installation permission checks.
- MCPs that you have personally disabled but an administrator still permits.
  This explicit binding applies only to the current sub-agent and doesn't
  enable the MCP for the main agent. An administrator-disabled MCP remains
  unavailable.

User-created sub-agents support four access paths. Platform defaults are
reached through autonomous main-agent dispatch or explicit natural-language
delegation. Orchestration ownership differs by path:

The composer provides two keyboard launchers. Typing `@` first shows the
currently available shortcuts for files, sub-agents, plan mode, batch
execution, workflow mode, and autonomous loops; continued typing searches
sub-agents directly, while choosing **Sub-agents** opens the complete picker.
Typing `/` groups commands and descriptions by plugin and skill; conversation
modes are selected through `@`. Both pickers support arrow-key navigation,
Enter or Tab to confirm, and Escape to go back or close. Skills, plugins, and
sub-agents switched off personally in the Capability Center remain in the
pickers. Sub-agents are labelled **Disabled · this turn only**; skills and
plugins are labelled **Disabled · stays loaded in this chat after use**. None
of these selections changes the Capability Center switch, but a successfully
loaded skill or plugin stays assembled on later turns in the
same chat. Globally
disabled, uninstalled, dependency-blocked, or unauthorized capabilities remain
omitted and cannot be reached by forging an ID.

The `+` menu at the lower-left of the composer also lets users select every
accessible sub-agent, skill, connector, and plugin directly, including items
they personally switched off. Selecting a connector adds an `MCP` chip and
explicitly activates that connector; after sending, the conversation history
keeps the connector as a badge. Once it is assembled successfully, the
connector also stays expanded on later turns in the same chat.
Explicit skill, connector, and plugin selections load the selected capabilities and guide the model to prefer them when relevant. They do not force tool_choice or reject replies without tool usage. Skill guidance recommends reading the selected SKILL.md before use. Ownership and availability checks still apply. Once loading succeeds, the
backend records the exact plugin installation id in chat state. Later turns
restore and revalidate it before default capability filtering, keeping MCP tool
names and prefixes stable. Uninstalled, globally disabled, dependency-blocked,
or no-longer-owned components are not restored.

- **Structured `@` delegation**: selecting one `@sub-agent` in the composer
  sends both `mention_agent_id` and its display name. The backend removes the
  display-only `@name` prefix and injects a per-turn delegation
  hint. The main model keeps its normal reasoning and token stream, and
  it is guided to prefer `call_subagent` for the selected target when relevant. The complete child execution happens inside that
  tool, with reasoning, tools, and text emitted as `subagent_event` entries
  under the real tool card. The main model then streams the integrated answer.
  The turn stays on the `main` route and does not permanently bind the regular
  chat to that sub-agent. Older clients that send only `mention_name` are
  accepted only when exactly one accessible agent has that name.
- **Explicit natural-language delegation**: a Chinese command that starts with
  `调用` or `请调用`, contains one unique and complete accessible sub-agent
  name, and ends with an action-oriented task resolves the target and injects a
  hint into the current user turn. The backend doesn't fabricate tool
  events or bypass the main model. The main model keeps its normal reasoning
  and streaming path, and it is guided to prefer `call_subagent` for
  the resolved target, with other tools available as needed. For example,
  `调用企业风险分析子智能体 分析杭州量知的风险` displays the `call_subagent` card when
  the model issues the real call. Child reasoning and tools arrive as
  `subagent_event` entries under that card, and the main model then streams its
  integrated final answer. The turn keeps the `main` route, while
  `call_subagent` and child tools retain their real audit logs. A personally
  disabled target can still be invoked through this explicit path. Ambiguous
  names, administrator-disabled or unauthorized targets, empty tasks, and
  discussion questions don't trigger a delegation hint.
- **Dedicated conversation**: a chat opened from the sub-agent detail page uses
  `agent_id`, so subsequent turns continue with that sub-agent.
- **Autonomous main-agent dispatch**: when neither a structured `@` selection
  nor the strict natural-language command matches, the main agent can use the
  `call_subagent` tool registered by
  `core/agent/subagents/dispatch.py`. Each child runs as a task on the parent's event
  loop in an empty ContextVar context, with its own run-owned MCP sessions,
  then returns text for the main agent to integrate. At most
  `SUBAGENT_MAX_CONCURRENT` (16, `core/agent/constants.py`) children run at once
  per event loop across all chats; further dispatches wait for a free slot. This path supports parallel
  sub-agents, task decomposition, and cross-domain synthesis.

## Intent router (automatic chat-mode selection)

The "智能路由" (intent router) entry in the mode menu (`mode_slug=auto` on the wire) is not a real mode. Each turn first runs one "user intent recognition" step that picks one of the candidate modes, then executes exactly that mode's existing pipeline (tool surface, prompt and iteration cap unchanged).

- **Availability**: `intent_router.enable` in Config "System Config → 智能路由" must be on and the user must hold `can_use_intent_router` (role / team / personal permission, off by default). When both hold, `GET /v1/chat-modes` inserts a virtual entry with `is_router: true` (`slug="auto"`) at the top of the list. The server re-checks the capability with `resolve_user_capabilities` every turn; if either condition fails the fallback mode is used without a model call.
- **Candidates**: the user's visible enabled modes intersected with `intent_router.candidate_slugs` (empty = every enabled official mode), minus `auto` and private modes. When the turn explicitly invokes a slash skill, plugin, connector or `@sub-agent`, modes that forbid manual invocation are removed as well; plan chats are never routed. A single remaining candidate is chosen directly. `auto` is a reserved slug and cannot be used to create a mode.
- **Strategies** (`intent_router.strategy`): `smart_keep` (default) recognizes every turn but only allows staying in the current mode or moving to a mode of at least the same capability tier; a downgrade verdict (for example standard → turbo) is treated as "kept" so the prefix cache survives. `per_turn` chooses freely each turn; `first_turn` recognizes only on the first turn and keeps that mode afterwards. The "current mode" is `intent_route.mode_slug` in the metadata of the conversation's previous assistant message.
- **The recognition request reuses the main request prefix**: the main agent is assembled for the current mode (the fallback mode on a first turn), and its own `_prepare_model_input` renders the system prompt, tool list, full history and this turn's question byte-for-byte as the main request will. The recognition instruction (the `intent_router` prompt kind's strategy text + candidate list + current mode + JSON-only output) is appended at the end. `tool_choice` is left alone and a tool call in the answer counts as a parse failure; thinking is off. When the verdict keeps the current mode the same agent is reused; only a switch rebuilds it for the new mode.
- **Model**: the `intent_router` role in model management. When unassigned, the conversation's actual main model is followed (including a model the user switched to, with thinking off); it never falls back to `summarizer`. A smaller dedicated model also receives the full context, trimmed from the oldest history when it exceeds that model's window. Usage is recorded in the run usage ledger with source `intent_router`.
- **Fallback**: a timeout (`intent_router.timeout_ms`, default 5000), unparsable JSON, a slug outside the candidates, a model error or a tool call all fall back to `intent_router.fallback_slug` (default `standard`); the conversation is never interrupted.
- **UI card and persistence**: recognition start emits a `tool_call` event with `tool_name="intent_recognition"` and display name "用户意图识别"; the end emits a `tool_result` with `status="success"` whose `result` holds `mode_slug / mode_name / reason / confidence / source / switched / previous_mode_slug / candidates / latency_ms / fallback_cause` (`source` is one of `llm / kept / single_candidate / first_turn_sticky / fallback`). Both arrive before any model output. The card is stored like any tool record, so it survives a history reload, and the assistant message metadata also gets `intent_route`.
- **Recovery, steer and handoff**: the verdict is written to the run context as `routed_mode_slug` / `intent_route` and copied into the run's recovery snapshot and request payload. Recovery, steer and handoff reuse it without recognizing again, and the task monitor shows the routed mode. Regenerate and edit-and-resend recognize again while the request is still `auto`; an explicitly selected mode is used as-is.

Source: `core/chat/modes/router.py`, `core/chat/modes/route_decision.py` (domain rules), `core/agent/turn/preparation/intent_routing.py` (recognition request and prefix reuse), `core/foundation/config/store/intent_router_options.py` (configuration).

## Evaluation gate (whether to ask the user to rate an answer)

By default every evaluable answer shows the evaluation card (满意 / 需修改 / 不满意); only background runs such as scheduled and loop tasks are excluded (`core/chat/evaluation/feedback.py::is_evaluable`). With the evaluation gate on, each finished answer triggers one background call to a lightweight model asking whether the user should be asked to rate it: greetings and simple Q&A, repeated follow-ups in the same chat and intermediate process turns no longer show the card.

- **Switch**: `evaluation_gate.enable` (off by default) and `evaluation_gate.timeout_ms` (default 5000) in Config "System Config → 评价判定". When off, or when the configuration cannot be read, everything behaves as before: no model call, and stored gate results are ignored. Only answers produced after the switch is turned on are gated; older answers are not decided retroactively.
- **Trigger**: inside the write that completes the turn, `core/chat/worker/ending/completion.py` calls `evaluation_gate.gate_expected` (switch on and the run evaluable; never for manual compaction). When it holds, the same write marks the message with `extra_data.evaluation_gate_pending = true`, and after the commit the background task is spawned next to follow-up generation without delaying the end of the stream. The spawn and the read-side `gating` list both rely on this one decision, so completions that take other paths (plan execution, plan generation, snapshot recovery) are never marked and never read as "gating".
- **Input**: rebuilt from the chat's stored history rather than by reusing the main request prefix. At completion the chat worker holds no agent object, the runtime has already shut the streaming agent down before yielding `meta`, and the stored answer may have been rewritten by the ontology output review, so the main request's prefix cannot be reproduced reliably. The input is the latest 30 user / assistant messages (no tool steps, the head of each message, more of the answer being judged), with earlier answers annotated "用户已评价：满意" or "已判定：无需评价" so repeated questions are recognised. The system prompt is the `evaluation_gate` prompt kind's principles plus the output format appended at runtime; when the request exceeds the model's window the oldest history is dropped first and this turn's question and answer always stay.
- **Model**: the `evaluation_gate` role in model management; when unassigned, the conversation's actual main model (`model_provider_id`) is followed with thinking off. Usage is recorded in the run usage ledger with source `evaluation_gate`.
- **Output and fallback**: the model outputs only `{"need_evaluation": true/false, "reason": "≤20 chars"}`, parsed leniently. A timeout, model error, unparsable output or tool call all count as "needs evaluation" (`source: "fallback"`, `cause` one of `timeout / model_error / parse_error / tool_call`); the conversation is never affected.
- **Storage**: the result is written to the assistant message's `extra_data.evaluation_gate`: `need_evaluation / reason / source (model | fallback) / cause / latency_ms / decided_at`. A rerun reuses the message and writes fresh extra_data, which clears the old result and gates the new answer again; a decision from the earlier run is not written once a newer run of the message has started. Edit-and-resend creates a new message that is gated anew; forks do not copy the key.
- **Read side** (derived on read; nothing is written before the result): besides `items` / `excluded`, `GET /v1/chats/{chat_id}/feedback` returns `not_needed` (answers judged not worth rating: no card, but the user may still rate them and `POST` feedback accepts it) and `gating` (marked, completed answers without a result yet whose delivery time is within `timeout_ms + 10s`; the frontend holds the card back), plus `gate_enabled`, the switch state used for the response. Answers still without a result after that are treated as needing evaluation. Both lists are `[]` when the switch is off. `GET /v1/chats/evaluations/pending` does not remind about `not_needed` answers, nor about answers still being decided. In the task monitor such unrated answers get the state `not_needed` (无需评价): not pending, not default-adopted, not spot-check; they stay out of the spot-check pool's preferred tiers and out of the rating-rate denominator, which is returned as `quality.asked` (`data.quality.asked` and `data.overview.quality.asked` of `GET /v1/config/task-monitor/board`). Auxiliary model calls (evaluation gate, follow-ups, intent recognition) count toward the run's tokens but not toward its model calls, failures or retries, and do not raise its complexity tier.
- **Write safety**: follow-ups and the gate merge their keys into the same message's `extra_data` almost at once after the turn; `ChatMessageRepository.update_extra_data` does a top-level merge in one atomic UPDATE (PostgreSQL `jsonb ||`, SQLite `json_set`), so neither drops the other's key. When the principles cannot be rendered or render empty, a warning is logged and the shipped `evaluation_gate.system.md` is used.

Source: `core/chat/evaluation/gate.py` (domain rules and read-side lists), `core/chat/evaluation/gating.py` (background task and model call), `core/foundation/config/store/evaluation_gate_options.py` (configuration).

## Default mode and the mode-switching permission

Administrators set two things per person in the permission editors (the "Chat experience" group of the role, team and user editors):

- **Default mode** (`default_chat_mode`): the mode new conversations start in. Either 智能路由 or any enabled official mode; private modes cannot be assigned. The first layer that sets it wins (personal → role → team), and unset everywhere means Standard mode. When several roles or teams on one layer disagree, the most capable wins (智能路由 > standard > turbo > others by slug). Saving checks that the mode exists and is enabled (`core/chat/modes/policy.py::validate_default_mode`).
- **Mode switching** (`can_switch_chat_mode`, on by default): when off, the composer's mode chip is locked to the default mode with a small lock, and the intent-recognition card no longer offers a rerun in another mode. The server calls `apply_mode_policy` on send, regenerate and edit-resend before project init (`/init` still forces Standard) and before assembly, replacing the request's `mode_slug` with the default, so the lock does not rely on the frontend. Migration `modeperm01` grants the bit to existing roles so users configured by role are not locked on upgrade.

The effective default is always a mode the user can run: a disabled or missing mode, or 智能路由 without `can_use_intent_router` or with the system switch off, falls back to Standard (`effective_default_slug`). `GET /v1/chat-modes` returns `default_slug` and `can_switch` next to `modes`; the composer uses them to start new chats and to lock the chip.

## Conversation summarization & context compression

Three complementary layers:

| Layer | Implementation | Trigger |
|---|---|---|
| Chat title summary | `core/models/completions/summarizer.py::ConversationSummarizer` (`summarizer` model role, `ENABLE_SUMMARY` flag), `POST /v1/summary` | Auto-titling new chats |
| Unified context checkpoint | `core/chat/compaction/service.py::run_compaction()`; pre-turn, mid-turn, and post-turn share one trigger ratio, handoff prompt, replacement shape, and persistent checkpoint | Context reaches the configured fraction of the model window |
| Deterministic overflow protection | `ContextConfig.tool_result_limit` bounds individual tool results first; failed compaction preserves the original context, and an over-budget final request saves a checkpoint and pauses | A tool result is oversized or unified compaction is temporarily unavailable |

Compaction cuts only at legal boundaries: history is first split into steps,
the longest recent region that fits `CHAT_COMPACT_RECENT_USER_MAX_TOKENS` is
kept verbatim (starting at a user message or at the start of a step, with
every earlier tool call already answered), and everything older goes to the
summary model. The replacement history is the summary followed by that region
unchanged. Mid-turn compaction tracks content blocks, so tool results appended to an
existing assistant message count as new context. The usage baseline is recorded
only after the model response enters context, avoiding double-counting its output.
Rewritten or replaced history is re-estimated; repeat compaction is skipped only
when the content has not changed since the previous compaction.

Compaction checkpoints are internal `system` messages; they do not
hide or delete any user-visible transcript entries. A checkpoint also stores
the backend's post-compaction estimate for the final system prompt, tool
schema, replacement history, and provider framing. When end-of-turn background
compaction starts, `meta.compaction_pending` makes the frontend poll
`GET /v1/chats/{chat_id}/context-usage` within the bounded summarizer window.
Once the new checkpoint commits, the gauge immediately switches to
`compaction_estimate` instead of waiting for another turn or page refresh.
The next primary model call replaces that estimate with fresh upstream usage.
Message-list responses and the next turn's `compaction_notice` continue to
return the same checkpoint boundary so refresh, stream replay, and cross-tab
recovery stay consistent.

## Oversized tool-result offloading

`core/agent/context/offloader.py::SandboxOffloader` implements the AgentScope 2.0 `Offloader` protocol: when context compression or tool-result truncation happens, the overflow is no longer silently discarded — it is written into the sandbox at `/workspace/.offload/` (`tool_<id>.txt` / `context_<hash>.txt`), the framework appends the path to the model-facing `<system-reminder>`, and the model can read it back on demand via `Read` / `bash`. Mounted only when sandbox tools are enabled (`SANDBOX_TOOLS_ENABLED=true`, default on); write failures never raise and degrade to an explanatory message.

## Chat sharing

`api/routes/v1/chat_shares.py` provides read-only share links:

| Endpoint | Description |
|---|---|
| `POST /v1/chat-shares` | Create a share link from selected messages; validity `3d / 15d / 3m / permanent` |
| `GET /v1/chat-shares` | Current user's share history |
| `GET /v1/chat-shares/{share_id}` | Anonymous access to shared content (with expiry check) |
| `POST /v1/chat-shares/{share_id}/revoke` / `restore` | Suspend / restore access |
| `DELETE /v1/chat-shares/{share_id}` | Delete the record |

Storage is Redis (`chat_share:*` key groups + TTL) with an in-process memory fallback when Redis is unavailable (dev only). Sharing a chat *inside a team project* is managed separately via `POST /v1/chats/{chat_id}/share` (**Enterprise Edition (EE)** — depends on the team system).

## Other entry points

The same orchestration foundation also powers: response regeneration (`POST /v1/chats/{chat_id}/regenerate`), edit-and-resend (`POST /v1/chats/{chat_id}/edit`), non-streaming `POST /v1/agents/responses` with `stream: false` (see [Automation](automation.md)), and scheduled automation (`orchestration/automations/`).

## Source map

| Topic | Path |
|---|---|
| Chat routes / SSE egress | `src/backend/api/routes/v1/chats/__init__.py` |
| Run decoupling / Redis Stream / resume | `src/backend/core/chat/worker/`, `api/routes/v1/chat_runs.py` |
| Streaming orchestration | `src/backend/core/agent/turn/main_turn.py` |
| Event mapping (reply_stream → SSE) | `src/backend/core/agent/loop/streaming/streaming_agent.py` |
| Runtime context assembly | `src/backend/core/chat/context.py` |
| Agent factory | `src/backend/core/agent/assembly/build.py` |
| Hooks | `src/backend/core/agent/loop/hooks/`, contract in `core/foundation/harness/hooks.py` |
| Citation extraction | `src/backend/core/agent/citations/` |
| Cross-chat references (cards / digests / paging) | `src/backend/core/chat/sessions/references.py` |
| Cross-chat history tools | `src/backend/core/agent/tools/reading/chat_history_tool.py` |
| Citation rendering | `src/frontend/src/utils/citations.ts`, `src/frontend/src/components/citation/` |
| Plan mode | `src/backend/orchestration/plans/`, `api/routes/v1/plans.py` |
| Sub-agent tool | `src/backend/core/agent/subagents/dispatch.py`, `edition_ee/routes/agents.py` |
| Title summarization / context compaction / window protection | `src/backend/core/models/completions/summarizer.py`, `compaction.py`, `core/chat/compaction/service.py`, `context_manager.py` |
| Oversized-result offloading | `src/backend/core/agent/context/offloader.py` |
| Chat sharing | `src/backend/api/routes/v1/chat_shares.py` |
| Follow-up generation | `src/backend/core/chat/suggestions/followups.py` |
| Frontend stream parsing / follow-up queue | `src/frontend/src/hooks/chatStream.ts`, `useStreaming.ts`, `components/chat/QueuedMessageCard.tsx` |

### Desktop tool permissions and operation confirmation

In hybrid mode, the cloud account owns the tool approval preset. Selecting a preset saves it
to both the cloud and the local executor; the selected value is displayed only after both
accept it. Opening the desktop interface or restoring local readiness checks and repairs the
local preset. Read or save failures show “Permissions not synced”; select a preset to retry.
Presets are read when a new run is assembled. Changing the preset does not automatically
release an existing run or its pending confirmations.

The confirmation bar uses a shared operation title and shows the operation and its path or
command. “Allow similar operations in this session” grants only the permission domain of the
current confirmation, leaving other domains unchanged.


### Desktop plugin tool completeness

In hybrid mode, locally installed instructions and cloud-authorized tools can belong to
different installations. A plugin appears in the loadable directory only when its required
MCP bindings are available for the run. An incomplete plugin cannot report a skill-only
activation as success, and its exclusive skills are omitted from the available surface.
Shared skills can still be provided by another complete plugin. Explicit invocation reports
the unavailable tools instead of silently substituting another source.

Hybrid mode does not start the local built-in MCP launcher. Scheduled-task, batch and chart tools
use the current account's cloud bindings under the same rules as other MCPs, without
tool-name exceptions. The legacy local-retention list and bridge-disable environment
switch have been removed. Independently configured local MCPs remain available;
same-name sources follow explicit user choices and normal resolution rules.

### Execution location for hybrid desktop channel bots

When adding a channel bot in the hybrid desktop client, choose Cloud or This device.
This also applies to WeChat QR binding. Existing bots default to cloud execution.
Local execution requires the local service to be ready. Bots use the default project
without a directory picker or project binding, and follow existing desktop tool permissions
when accessing local content. Remove and re-add an existing bot to change its location.

Keep the computer online, the desktop account signed in and the local service running.
Minimizing to the tray works while that service remains active. The list shows channel
connection and device online status separately. Offline, interrupted or disabled local bots
do not switch to cloud execution. Uncertain work is not automatically retried; check the
desktop record before resending. Operations requiring confirmation stop with a notice;
resolve permissions on the desktop before starting a new request.

Cloud services continue to handle channel ingress, credentials and message delivery.
Local execution is not fully offline: models and configured cloud tools still use their
services, and replies and returned files pass through the cloud and channel platform.

WeChat QR confirmation saves the binding. The list shows Connecting until the first valid receive response.
Credential tests check both HTTP status and WeChat business error codes. A successful test validates
credentials only; it does not change long-connection health. In multi-worker deployments, the elected
receiver reconciles bindings about every three seconds. Adding, disabling or deleting a bot requires no restart.

### Subagent execution details

Subagent invocation rows show a status indicator, the agent avatar, its name and elapsed time. Clicking the row opens that invocation in a dedicated right-side Canvas tab instead of expanding its process beneath the message. The running animation is separate from the avatar. Ordinary tools retain their existing expand/collapse behavior.

The detail view reuses the main transcript’s tool batches, thinking and answer UI, including the same process visibility setting and collapsed defaults. It adds no separate parameter or execution-process sections. Completed invocation rows have no checkmark. It follows live updates until the reader scrolls up. Repeated invocations remain separate and coexist with file and plugin tabs. History uses saved data: at most 200 sub-steps and approximately 16,000 characters per string tool output; already truncated data cannot be recovered.

Skill loading, plugin loading and tools with an unambiguous connector owner display the corresponding capability-center logo. Plugin-contributed tool icons take precedence. The running indicator remains separate from the logo, with existing click and collapse behavior unchanged. Ordinary tools retain their category icons.

Canvas omits the fixed “【agent name】的回复：” heading added by the tool response wrapper while preserving the agent’s answer. Tool batch headers fill the transcript width from their first render and keep the same width when individual tool details are expanded or collapsed.

Tools inherit their connector logo; skills and tools belonging to a plugin inherit the plugin logo.


### First response timeout

Once a normal chat workflow starts, it has 600 seconds to produce visible text, reasoning text, or a tool interaction. Otherwise the run ends with “当前模型调用量大，算力资源紧张，请稍后再试！” (The model is busy; please try again later). Heartbeats, empty deltas, and setup status events do not satisfy this deadline. After the first meaningful response, only the existing inactivity timeout applies. The timeout is persisted and remains available after refresh or stream replay.

### Human interactions with multiple workers

User questions, file and automation confirmations, host/tool permission approvals, and design choices store requests and decisions in a shared TTL store. Any worker can validate and accept the answer; the original tool call resumes on its owning worker, without starting another model task or replaying the tool. The first valid decision wins. Session approvals remain scoped to the original permission domain and path/command. Refresh recovery reads the same shared state. Pending records stop being advertised after a lost owner's lease expires; a server restart does not automatically replay interrupted operations. Redis-free desktop deployments use the single-process memory backend.

Yida QR login and organization selection also use shared TTL state, allowing the same login flow to continue after a worker switch or page refresh.

## Markdown chat input

Chat keeps one input box without an additional formatting toolbar. Completed Markdown markers such as **bold**, *italic* and inline code turn into editable formatting. Headings, lists, quotes and code fences are also supported. Enter sends in text and all structured blocks, including code; Shift+Enter adds a newline. The send button is unchanged. IME confirmation and @ / slash menu selection keep their existing behavior.

Shortcuts include Ctrl+B for bold, Ctrl+I for italic, Ctrl+E for inline code, Ctrl+Shift+S for strike-through, Ctrl+Shift+7/8 for ordered/bullet lists, Ctrl+Alt+C for code blocks, Ctrl+Z for undo, and Ctrl+Shift+Z or Ctrl+Y for redo. Use the corresponding Command shortcuts on macOS.

Pasting Markdown or formatted HTML preserves common structures. A single paragraph joins the current line at the cursor without extra line breaks or blank lines; original line breaks and multiple paragraphs remain. Ctrl+Shift+V pastes literal text. Copying a message supplies Markdown and formatted HTML with the same content semantics. Assistant HTML formatting tags are not copied as literal text; user-authored HTML examples and code remain literal. Empty streamed text fragments do not create paragraphs, existing paragraph separators are not duplicated, and lists or code blocks do not receive automatic trailing empty paragraphs. Code rendering does not append a newline. Consecutive spaces within inline code are preserved. Plain messages retain authored line breaks and spaces. Multiline HTML examples remain literal code. Repeated copying preserves nested ordered tasks, backticks within code, and literal heading or list markers in ordinary text. SSH destinations and other implicit email-shaped text remain plain text; explicit Markdown mail and web links are preserved. Browser newline markers attached to copied selections are excluded from pasted content. Layout newlines between HTML tags do not become blank content lines; explicit breaks, empty paragraphs and code indentation remain. User messages, history, shares and re-editing use consistent formatting. HTML examples and image Markdown that is not editable retain their literal content; user Mermaid fences remain visible code. Previously lost formatting cannot be recovered.

Shift+Enter continues list/task items; an empty item exits the list. Headings continue as paragraphs and blockquotes continue or exit. Tab/Shift+Tab indent/outdent list items. Tab in the last table cell adds a row. Type pipe table header and delimiter lines followed by Shift+Enter to create a table. Task markers [ ] / [x] followed by a space and Markdown links [text](URL) convert while typing. Standard task-list Markdown also works when pasted or edited.


### Context usage update ordering

The gauge reports occupancy for the latest primary model call, rather than cumulative billing across repeated calls.
After a compaction checkpoint commits, the API returns its compressed baseline estimate. A later model call in the same turn can replace it with fresh measured usage.
Snapshots follow server capture time. Delayed history responses cannot overwrite newer statistics, and edit-and-resend invalidates older requests.
Categories remain estimates. Switching models labels the previous model snapshot as awaiting calibration. Overflow shows the actual percentage, such as 120%, while the ring draws at most one full circle.

Editing and regenerating use the model, conversation mode, and thinking effort currently selected in the composer. Modes with locked effort use their default. When older clients omit these selections, the backend restores the saved turn selections. Attachments and skill references remain attached to the turn.

### Context compaction progress and /compact

Automatic compaction appears as “Compacting context” inside the conversation's tool-call section. The collapsed header keeps the status visible; expanding it reveals a separate compaction step. Compaction does not increase the tool count. Completed, failed and interrupted states remain visible in history, and background work can be observed after a page reload.

Send `/compact` to compact the current conversation, or select “Compact the current conversation context” from the slash-command suggestions. This command reuses the existing compaction coordinator without invoking the main reply model. A short context, an already running compactor or disabled compaction produces an explicit explanation. Retry failed or interrupted work with `/compact`. The visible transcript is retained; only the context read by subsequent model calls changes.

History responses and streamed compaction notices use the same context projection. The current model window takes precedence over an older snapshot when model switching is disabled or the window changes. The window comes only from the backend (the snapshot `context_window` or the model's configured `context_length`); the frontend neither infers it from the model name nor assumes a default. When both are missing, only the used token count is shown, without a percentage or bar, and the composer's near-full warning does not appear until the context length is set in model management. Post-turn refresh waits for the target phase to finish; an earlier mid-turn checkpoint does not stop polling.


Post-turn automatic compaction uses measured usage from the current persisted
assistant message when available. A byte estimate cannot veto that measurement.
The window and provider identity follow the endpoint actually called, including
the default model and failover. Streaming saves and final commits serialize on
the same run record so a delayed save cannot overwrite final usage.


## Standalone chat links for projects and agents

Open a project or agent API dialog and select **Enable public chat**. The resource gets a dedicated URL with copy, open, and disable controls. Publishing requires API management permission for that resource.

Anyone with the link can chat without signing in. The page reuses the main conversation renderer and displays the resource name. Its sidebar contains only the current visitor's conversations for that entry. Visitor identity is kept in the current browser; clearing browser storage or switching browsers loses access to the earlier visitor's history. Visitor conversations are isolated.

The standalone page accepts text and omits account navigation, project switching, personal-space imports, and agent switching. Usage is charged to the publisher. Disabling the link rejects new requests and cancels active runs for the link. Runtime capabilities, project context, and tool configuration follow the existing project or agent API behavior, without additional capability restrictions.


## Personal Agent conversation and cloud computer (EE)

The message scrollbar sits at the conversation area's right edge while the transcript and composer keep a centered, limited width. When a canvas opens, the scrollbar follows the remaining conversation area.

The cloud computer distinguishes waiting to start, preparing, recovering, connection failure with retry, and connected states. It can be opened only when connected. Its dedicated controller uses its own authenticated address and server routing information; ordinary sandbox endpoint acceleration must preserve both.

Standalone chat pages reuse file/image uploads, model and reasoning controls, tool approval presets, and approval prompts from the main chat. Available models follow the same admin configuration. Each link visitor has separate approval preferences; changing them does not change the publisher’s account settings.


## Sidebar task reminders

Conversation rows use a blue breathing dot while running, green for completed unread results, amber when input or approval is required, and red for failures. A pending user decision takes priority over the running state. Cancelling a task does not produce a success reminder.

When the conversation is visible and focused, scrolling to its loaded final reply acknowledges that result. The completion indicator disappears without leaving a check icon; clicking a failed history row immediately clears its red dot, without requiring a scroll to the failed reply. A later failed run in the same conversation shows a new red dot. Reminders continue to update while navigating to other pages. Failed network requests preserve the existing state; disconnection never implies completion. Reduced-motion mode displays static indicators.

Read acknowledgements are stored in this browser per account and backend, and synchronized between same-browser tabs. Cross-device read synchronization is not provided. On first use or upgrade, existing results are acknowledged once as history; only later completions create new unread reminders. Active tasks and tasks needing attention retain their status.

For ordinary conversations, amber reminders follow actionable question, file confirmation, or design selection requests only. Removing the last pending interaction clears the amber reminder immediately. A backend pause or cached waiting verdict alone does not show amber. Desktop clients need an updated bundled frontend.


Model history is separate from display records. Compaction progress, display reasoning and tool cards do not reconstruct model history. Canonical steps preserve the model's actual reasoning, tool calls and results. Each fallback candidate is checked against its own context window before dispatch. A budget pause retains completed results and prevents automatic replay from the original prompt.
