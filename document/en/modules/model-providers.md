# Model Providers

> Last updated: 2026-10-15

HugAgentOS talks to any large-language-model endpoint that speaks the **OpenAI-compatible protocol** (vLLM, Ollama, DashScope, DeepSeek, API gateways, …). Model configuration is database-driven: administrators register *model providers* in the Config console and bind them to *roles* (main reasoning, summarization, embeddings, …); everything flows through `ModelConfigService` with snapshots validated against the database revision, so configuration changes take effect without a restart. The `MODEL_URL` / `API_KEY` / `BASE_MODEL_NAME` environment variables remain only as compatibility fallbacks and for injection into MCP subprocesses.


In Config → Model Management (EE), use the switch in the provider list's Status column to enable or disable a model directly. Status changes do not test upstream connectivity, so an offline model can still be disabled; failed saves retain the previous state. The edit dialog no longer includes an enable switch, and editing other settings preserves the enabled state. New models are enabled by default.

## Configuring models: providers + roles

Two tables (`core/foundation/db/models/`): `model_providers` (base_url / api_key / model_name / extra_config / is_active) and `model_role_assignments` (role_key → provider_id). Roles are defined in `core/models/repository.py::ROLE_DEFINITIONS`:

| role_key | Purpose | Type |
|---|---|---|
| `main_agent` | Main agent reasoning (required; chat endpoints return 503 if missing) | chat |
| `subagent` | Shared subagent model (optional; follows the user's selection by default) | chat |
| `summarizer` | Chat title summary + classification | chat |
| `followup` | Follow-up question generation | chat |
| `evaluation_gate` | Evaluation gate (unassigned: follows the chat's main model, thinking off) | chat |
| `memory` | Memory extraction (mem0) | chat |
| `embedding` | Text embeddings (KB / memory) | embedding |
| `reranker` | Retrieval re-ranking | reranker |
| `plan_agent` | Plan-mode reasoning (falls back to main_agent) | chat |
| `loop_reviewer` | Autonomous-loop review and planning (falls back to main_agent) | chat |
| `kb_wiki` | Knowledge-base Wiki entity extraction (offline batch; a cheap model is usually the right choice) | chat |
| `vision` | Image understanding (vision bridge) — see below | chat |

`extra_config` supports keys such as `temperature` / `max_tokens` / `timeout` / `context_length` (context window, used for compression thresholds) / `supports_reasoning_effort` (whether thinking-effort levels are supported) / `supports_vision` (whether the model reads images natively) / `api_protocol` (wire protocol, see below).

### Shared subagent model

Select a chat provider under **Config → Model Management → Role Assignments → Subagent** to use it for all built-in and custom subagents (EE console; CE exposes the same role under Settings → Model Services). Changes apply when the next subagent is created; running tasks keep their model.

Precedence is **shared subagent model → an agent's existing explicit model → the user's current model selection → main-agent default**. The shared role is unassigned by default. Subagents without an individual override follow the user's selection. Clearing the assignment or deactivating its provider restores this fallback order. The shared role uses the provider's parameters; individual parameter overrides remain effective when no shared model is assigned. Subagents inherit the current thinking mode, and dynamic model switching does not replace their selected model with the system default.

### Wire protocol: Responses by default, chat completions only as a fallback

The pinned AgentScope version natively parses raw reasoning and summary events from Responses. The platform preserves each event's `item_id` and part index to prevent streaming failures and keep distinct reasoning items and parts separate.

OpenAI-compatible endpoints come in two wire protocols: the older `POST /chat/completions` and the newer `POST /responses`. The platform **defaults to Responses**, because it carries the model's reasoning as a first-class `reasoning` item that can be handed back verbatim on the next turn; `/chat/completions` has nowhere to put reasoning, so it has to be smuggled through a `reasoning_content` field. Chat completions is used only for endpoints that genuinely do not route `/responses` — commonly thin relay gateways.

The choice lives in `extra_config.api_protocol` (`responses` / `chat_completions`). It is never inferred from the vendor name: saving a provider probes the endpoint, and only an endpoint that clears both stages is recorded as Responses-capable.

1. **Is the route there?** Post to `{base_url}/responses` **without an `input` field**. An endpoint that serves the path rejects the body during request validation (no inference runs, so no tokens are billed); one that does not answers 404.
2. **Are tool results honoured?** Replay a one-call history whose tool result carries a token the model could not otherwise know, and see whether the answer repeats it or re-issues the same call. This stage does run inference — bounded to a few hundred tokens, at configuration time only, never on the request path.

The second stage is not redundant: **serving the route is not the same as speaking the protocol.** A self-hosted Qwen3.6 endpoint answers `/responses` perfectly well yet ignores `function_call_output` entirely — the model never sees a tool result and calls the same tool forever, deadlocking the agent loop. That is worse than not supporting Responses at all, so such an endpoint is recorded as chat completions.

A rejected credential, an unreachable endpoint, or an inconclusive second stage records nothing and is retried on the next save or restart. Providers that predate the upgrade are filled in once at backend startup; when the probe grows stricter it records a version (`api_protocol_probe_version`) so answers from the older test are re-verified on the next start, while an operator's explicit choice is never touched.

An explicit choice made in the "wire protocol" field of the model form always wins and is never overwritten by probing. Azure OpenAI addresses Responses per deployment, a URL shape the shared client cannot build, so it always uses chat completions.

For endpoints driven over chat completions, saving also probes which field carries thinking (`reasoning_content` or `reasoning`) and records it in `extra_config.reasoning_field`: one short request with the default thinking switch, disconnected at the first thinking chunk. A tool-calling round must hand the model's own thinking back under its own field name; the model is built with this value, so nothing is decided during a chat. An answer arriving first records an empty string (no thinking under that switch); a failed request records nothing, and pre-existing providers are filled in at startup. Without a recorded field, thinking is handed back as `reasoning_content`.

Saving a chat model also settles how to turn its thinking off, recorded in `extra_config.thinking_off` (`core/models/thinking/thinking_off.py`). Endpoints disagree on the switch, so it is observed, never guessed from the model name: one short request (`max_tokens` 32) on the endpoint's own wire with no switch; a reply without thinking (no `reasoning_content` / `reasoning` text, no non-empty `<think>` block, no counted reasoning tokens) records `not_thinking`. Otherwise the candidates are tried in order and the first whose reply carries no thinking is recorded: `chat_template_kwargs` (`{"enable_thinking": false}`, what every endpoint used to receive), `enable_thinking` (top-level `false`), `reasoning_effort_none` / `reasoning_effort_minimal` (`reasoning_effort`, or `reasoning.effort` on the Responses wire), `no_think_prompt` (`/no_think` ahead of the latest user message). A 400/422 means that candidate is refused; nothing working records `unavailable`. Auth, network and 5xx failures record nothing. Only OpenAI-wire endpoints are probed (Azure's transport strips extra fields). Changing the endpoint, model, vendor or wire protocol clears the value so the next save probes again.

Pre-existing chat providers are filled in at startup after the protocol and thinking field. A row still unsettled at first use is probed once then (an auxiliary call waits at most its own timeout; a model build never waits and settles in the background) and the answer is written back to the row; until then requests send what they sent before (`chat_template_kwargs` on chat completions; nothing for auxiliary calls on Responses). The value is read wherever a caller wants thinking off: "fast"/"turbo" mode and the loops and plans that run in it, title summaries, follow-up questions, compaction summaries, knowledge-base descriptions and the other single-turn auxiliary calls. Turning thinking off stays the caller's intent; only its translation to the wire comes from this value. The memory extractor reads its model's facts too: thinking is read from the recorded `reasoning_field`, and the 3000-token reasoning headroom is added only when the facts say the model thinks (or nothing has been probed yet).

### Context-window auto-detection

`context_length` drives the request-assembly budget and the auto-compaction threshold. Getting it wrong makes a model compact at half its real window, so there is **no runtime fallback** — a model left with an empty value cannot serve traffic. To spare operators the manual lookup, the field is filled in from the upstream when a provider is saved with it empty, and the model form carries an "Auto-detect" button that triggers the same discovery on demand (endpoint: `POST /v1/models/providers/detect-context`).

Sources are tried in order of trust, stopping at the first hit:

| Source | How | Confidence |
|---|---|---|
| Provider model listing | `GET {base_url}/models`, reading `max_model_len` (vLLM / SGLang), `context_length` (OpenRouter and friends) or `max_input_tokens` (LiteLLM gateways) off the matching entry | High |
| Ollama | The native `POST /api/show` response's `model_info.<architecture>.context_length` | High |
| Upstream limit error | One request whose `max_tokens` far exceeds any real cap: the upstream rejects it during parameter validation (no inference, no tokens billed) and often names the real window in the error text | Medium |
| Model-family inference | Matching the model name against known families' typical windows | Low |

Two safety boundaries:

- **Only signals that unambiguously name the context length are adopted.** When an upstream reports nothing but a `max_tokens` cap — which on most vendors is far smaller than the context window — the number is recorded in the detection trail for a human to read but is **never** stored as the window; adopting it would recreate the compact-at-half-window bug.
- **No over-long-prompt probe.** It is the most reliable signal on self-hosted vLLM, but gateways may genuinely accept and run inference over a six-figure-token prompt, which costs real money.
- A manually entered value **always wins**: detection only ever writes into an empty field. Auto-filled values are marked with `context_length_source` and shown in the console as "not yet confirmed"; saving the provider once confirms them.

### Embedding dimensions

Two facts about an embedding model are recorded, never guessed: its native output width, and whether the endpoint honours the OpenAI `dimensions` parameter (matryoshka truncation; qwen3-family endpoints reject it, some others accept and ignore it). When an embedding model is saved or tested, the backend sends two tiny `/embeddings` requests: one without the parameter to measure the native width, and one with `dimensions` (the configured target, or half the native width when none is set). Support counts only when the reply is exactly the requested width. The result is stored in `extra_config` (`embedding_native_dim`, `embedding_accepts_dimensions`, `embedding_probed_for`); all reading and writing lives in `core/models/retrieval/embedding_facts.py`.

- The form's "Dimensions" field (`extra_config.dimensions`) is an optional target. It is sent, and used for vectors and collections, only when the endpoint supports it; otherwise it is omitted, vectors keep the native width, and a warning is logged. Leave it empty to use the native width.
- The facts are bound to endpoint + model name + target. Changing any of them makes them stale and triggers a new probe; editing other fields does not. An inconclusive probe (unreachable upstream, rejected credentials, 5xx) writes nothing.
- Embedding models saved before this existed are probed once by an idempotent startup backfill. If the upstream was unreachable then, the first use probes once and persists the result; afterwards the runtime only reads the record. There is no default width: if the facts still cannot be settled, knowledge-base and memory operations fail with "output width not yet probed" instead of creating a collection at a guessed width.
- If the recorded width differs from an existing knowledge-base collection, the operation aborts and keeps the collection; re-index through the explicit rebuild flow. The pgvector memory table likewise refuses silent schema changes.

## Vision bridge: giving text-only models eyes

Flagship text models such as DeepSeek, GLM, and the text-only Qwen builds cannot see images. The vision bridge does not replace the main model — it hangs a transcription channel off the side of it:

```
image → multimodal model → structured text evidence → injected into the main model's context
```

The main model only ever consumes text. Enabling it takes one step: assign a multimodal model to the **`vision` role** in Model Management (qwen-vl, GLM-4V, gpt-4o, gemini — any OpenAI-compatible endpoint works; the Anthropic and Gemini native protocols are supported too).

Resolution order:

1. The model actually serving this conversation has `supports_vision` set → **the image is passed through untouched** (highest fidelity);
2. Otherwise, if a `vision` role is assigned → the bridge transcribes it;
3. Neither → the model is told explicitly that it cannot read images and the user is pointed at Model Management, rather than the image being silently dropped.

**The transcription contract** is six fixed fields: `summary`, `ocr` (full transcription plus lines), `layout` (regions in reading order), `semantics` (scene / intent / entities / relations), `visual` (dominant colors / style / notes), and `uncertainty` (anything unreadable or ambiguous). It deliberately carries **no** pixel coordinates and **no** confidence scores — those are exactly the fields vision models fabricate most convincingly. Whatever cannot be read goes into `uncertainty` instead of being invented.

**Where it applies** (assigning the role turns all of this on at once):

| Situation | Behaviour |
|---|---|
| User uploads an image or pastes a clipboard image into the chat composer | Transcribed and injected at the start of each turn |
| Agent reads an image in the sandbox or "My Space" | With a multimodal main model `Read` returns the image itself; otherwise `type=image_evidence` instead of `type=binary` |
| A tool returns an image (e.g. chart rendering) | Transcribed and substituted, so the agent can check its own output |
| A group-chat bot receives an image attachment | `channel_read_attachment` points at `read_image` |
| The agent needs to look at an image itself (checking a screenshot / chart / slide it just rendered) | `read_image(file_path/file_id)`: a multimodal main model sees the pixels; in bridge mode it returns text evidence and accepts `focus="…"` for a targeted look. One tool name, the matching variant is registered by main-model capability |

**Cost and limits**: every new image costs one multimodal call (a few seconds of added time-to-first-token). Evidence is cached per image + model + focus (7 days by default), so looking at the same picture again is free. Size limit, cache TTL, concurrency, and timeout are the `VISION_*` environment variables.

**Security**: text inside an image is treated as **untrusted external input** — the prompt requires the vision model to treat the image strictly as data and never follow instructions found inside it, and the injected evidence is wrapped in an `<image-evidence>` fence that says where it came from. Images are validated by file-header magic bytes, so content that claims to be an image but isn't is rejected. This is mitigation, not a guarantee: images from untrusted sources still deserve caution.

### Management API (api/routes/v1/models.py, CONFIG_TOKEN)

| Endpoint | Description |
|---|---|
| `GET/POST/PUT/DELETE /v1/models/providers...` | Provider CRUD; saving performs a **real connectivity pre-check** (hits `/chat/completions`, `/embeddings`, or `/rerank` by type) and returns 400 on failure; base_url is normalized to `…/v1`; api_key is masked in responses |
| `POST /v1/models/providers/{id}/test`, `POST /v1/models/providers/test` | Connectivity test for saved / unsaved configs |
| `GET /v1/models/roles`, `PUT/DELETE /v1/models/roles/{role_key}` | Role assignment (validates provider type matches the role; referenced providers cannot be deleted) |
| `GET /v1/models/export`, `POST /v1/models/import` | Cross-environment model config migration; exports omit api_key and vendor credentials. Imports preserve existing credentials when omitted; new providers have an empty key and require separate credential setup |
| `GET /v1/models/capabilities` | **Public endpoint**: exposes non-secret capabilities for the main and selectable models, including thinking levels, defaults, and context windows |

Every model configuration write commits a database revision in the same transaction. Each worker reads that revision at most once a second and, when it moved, reloads roles, providers, and failover candidates from one SQL snapshot. A change committed in the same process applies on the next lookup; one from another process within a second. No restart is required. Model instances are isolated per event loop; running tasks retain their starting model.

## Model factory (core/models/chat/factory.py)

Runtime model instances are built by `make_chat_model()`, which dispatches on the provider spec (`get_spec(provider)`): the `native` engine uses the native provider implementation, the `litellm` engine goes through LiteLLM, and everything else (azure_openai and all OpenAI-compatible presets) uses `OpenAICompatChatModel`, switching to the Responses protocol when required. It always returns an AgentScope 2.0 `ChatModelBase`.

1. **Request and streaming read timeout**: `make_chat_model()` pins the timeout to 600 seconds so legacy provider/agent settings cannot restore shorter streaming timeouts. It bounds an individual request/read, not the whole multi-turn task; retries and failover may still add to the total wait.
2. **Thinking-chain switch**: with thinking on, OpenAI-compatible endpoints like Qwen / MiniMax receive `extra_body.chat_template_kwargs` (`enable_thinking` / `thinking` / `reasoning_effort`) on every call. With thinking off (`disable_thinking`), the model sends exactly the control probed for it (`extra_config.thinking_off`, see above), including the `/no_think` prompt switch on the latest user message when that is what the endpoint honours.
3. **Context window**: when `context_size` is not passed, the real window is resolved by model name from the admin model configuration; an unconfigured model raises an error so the configuration gets completed.

Retry policy: the model layer runs with `max_retries=0`; the agent layer's `ModelConfig(max_retries=3)` owns retries exclusively, avoiding multiplicative double-retrying.

## Dynamic model switching (chat_mode)

Each frontend message may carry `chat_mode` (`turbo / fast / medium / high / max`); before the reply starts, `core/agent/loop/hooks/` (`on_reply`) hot-swaps `agent.model`:

```
chat_mode → hooks._resolve_chat_mode(agent.state)
          → hooks._get_main_model(mode)        # event-loop-local instance cache, invalidated by database revision
   turbo/fast → disable_thinking=True, sent as the model's probed thinking-off control (turbo additionally narrows the agent to retrieval-only tools at assembly time)
   medium → thinking on (with effort=medium when supports_reasoning_effort)
   high/max → reasoning_effort=high/max (endpoint must declare support)
```

Legacy clients that only send `enable_thinking` are mapped to medium / fast. This is the AgentScope 2.0 incarnation of the old 1.x "pre_reply dynamic-model hook" — the hook factories were refactored into middlewares, and `core/foundation/harness/hooks.py` now only hosts pure-function helpers.

## Environment variables and MCP subprocess injection

| Variable | Status |
|---|---|
| `MODEL_URL` / `API_KEY` / `BASE_MODEL_NAME` | No longer read by the main path; kept in `core/foundation/config/settings.py` and a few legacy paths (e.g. `features/knowledge/enrichment.py`) as fallbacks |
| MCP subprocesses | `core.models.mcp_env.mcp_env_overlay()` maps the `main_agent` / `embedding` / `reranker` roles back to the legacy variable names (`MODEL_URL`, `OPENAI_API_KEY`, `MEM0_EMBED_*`, `RERANKER_*`, …); long-lived MCP containers use `core/foundation/config/store/mcp_server_env.py::get_runtime_value()` to consult the DB first and fall back to env, so console model changes reach MCP tools immediately |

Full variable list: [Environment Variables](../deployment/environment-variables.md).

## Personal API keys

Users can issue personal keys for programmatic access to the platform API (`api/routes/v1/api_keys.py` + `core/foundation/auth/scoped_access/api_keys.py`):

- Plaintext keys look like `sk-jx-<random>` and are **returned exactly once at creation**; the DB stores only a SHA256 hash + prefix. Expiry options 7/30/90/180/365 days or never; enable/disable and revoke supported.
- Usage: `Authorization: Bearer sk-jx-...`; the auth layer (`core/foundation/auth/backend.py`) recognizes the prefix and resolves the key to a user context via `resolve_api_key`, checking enabled/unrevoked/unexpired.
- Gated by the `can_use_api_key` permission flag (`users_shadow.metadata`). The Community Edition simply switches it on; **centralized per-user governance by an organization administrator is Enterprise Edition (EE)**.

Endpoints: `GET/POST /v1/me/api-keys`, `PATCH /v1/me/api-keys/{id}` (toggle), `DELETE /v1/me/api-keys/{id}` (revoke).

## Billing and usage

Token usage is accumulated into the end-of-stream `meta.usage` (`core/agent/loop/streaming/streaming_agent.py` sums `ModelCallEndEvent`s) and persisted with the message. Two console report groups sit on top (`CONFIG_TOKEN`):

- **Usage logs** `api/routes/v1/admin_usage_logs.py`: `GET /v1/admin/usage-logs` (detail), `/counts` (run and token totals), `/models` (distinct model names).
- **Billing reports** `api/routes/v1/admin_billing.py` (**Enterprise Edition (EE)** — part of the full admin console): `GET /v1/admin/billing/summary` (cost aggregated by user/model), model pricing CRUD (`/pricing`, input/output unit prices, currency), `GET /v1/admin/billing/export` (CSV cost export).

Community Edition users can see their own token usage; organization-level billing aggregation, pricing management, and cost export belong to EE, with quota enforcement on the EE roadmap.

## Source map

| Topic | Path |
|---|---|
| Model factory | `src/backend/core/models/chat/factory.py` |
| Role resolution service (DB + cache) | `src/backend/core/models/config.py` |
| Role definitions / provider repository | `src/backend/core/models/repository.py` |
| Management API | `src/backend/api/routes/v1/models.py` |
| Model selection by chat mode | `src/backend/core/models/selection_hook.py`, hook contract in `core/foundation/harness/hooks.py` |
| MCP env injection | `src/backend/core/models/mcp_env.py::mcp_env_overlay`, `core/foundation/config/store/mcp_server_env.py` |
| Personal API keys | `src/backend/api/routes/v1/api_keys.py`, `core/foundation/auth/scoped_access/api_keys.py`, `core/foundation/auth/backend.py` |
| Usage logs / billing | `src/backend/api/routes/v1/admin_usage_logs.py`, `api/routes/v1/admin_billing.py` |
| Fail-fast on missing main model | `src/backend/api/routes/v1/chats/__init__.py::_ensure_main_model_configured` |

### Child cancellation and parameter overrides

Individual temperature, output-length, and timeout overrides also apply to failover candidates. Cancelling the parent withdraws queued child calls and cancels running child coroutines. Cleanup completes before the cancellation log and terminal event are emitted, including for repeated cancellation and direct agent conversations.

## Model-specific thinking levels

Enable multi-level reasoning in Config or Settings → Model Services, select Low, Medium, High, Extra High, or Maximum, then set an upstream value for each enabled level and choose an enabled default. Values accept nonblank strings or positive integers; integers are sent as JSON numbers. Labels and values are independent: Maximum may map to `max` or `100`. The new-form template is Medium/High/Extra High and must be checked against the provider. Custom mappings currently apply to the OpenAI-compatible engine.

Settings live in `extra_config.reasoning_effort_levels` (`[{key, value}]`) and `default_reasoning_effort`. Chat shows the selected model's enabled levels. Switching to a model that lacks the current level selects its default. The backend applies the same rule for older clients, subagents, and failover. Fast and Turbo still disable thinking. Unedited legacy models retain their existing three levels and historical Responses `max → xhigh` mapping; explicitly configured values are sent unchanged.

Detect thinking levels first reads upstream model declarations, then sends at most five small parameter probes (32 output tokens and a 12-second timeout per request). Probes may incur a small amount of model usage. Explicit validation errors can reveal the complete vocabulary and integer range. Results only fill the form for review and saving. Authentication, rate limiting, and transport failures do not prove lack of support and do not erase existing settings. HTTP success only proves acceptance; a gateway may ignore the parameter, so actual reasoning strength is not verified.

`POST /v1/models/providers/detect-reasoning` requires model-management authorization and does not persist settings. It returns `levels`, `default`, `source`, `notes`, and optional `numeric_range`. Sources distinguish model metadata, validation declarations, and accepted probe requests.


## Voice input and audio models

The chat composer offers a microphone button. Click to record, then confirm to transcribe. Text is inserted at the original cursor and can be edited before normal submission. Sending is blocked during recording/transcription. Cancel or Escape releases the microphone. Failed transcription can reuse the recording for retry. If the draft changed, the transcript is preserved separately for explicit insertion or copying. Changing chats or accounts cancels the operation.

Administrators can add an **Audio model** (`provider_type=audio`) in Settings → Model Services, or Config → Model Management (EE). Select **Audio transcription (OpenAI compatible)** and assign the **Speech to text** (`audio_transcription`) role. The service URL may remain empty until deployment. No endpoint, credentials, or default model is provisioned; chat models are never used as a fallback. Audio models are excluded from the chat model selector.

After deployment, enter a Base URL including its version path, such as `https://asr.example.com/v1`, and the actual model name. The service must implement `POST {base_url}/audio/transcriptions`, accepting multipart `file`, `model`, and `response_format=json`, and returning `{ "text": "transcript" }`. An optional API Key is forwarded as Bearer authentication. Connection tests send half a second of silent WAV and accept empty text; they validate the protocol, not recognition quality. Native Qwen3-ASR or SenseVoice services need a compatibility adapter if they do not expose this wire format.

`GET /v1/audio/status` exposes readiness and the duration limit. `POST /v1/audio/transcriptions` accepts a raw `audio/wav` request body. AudioWorklet captures microphone PCM; the browser converts it to 16kHz mono 16-bit WAV, limited to 120 seconds. The backend checks content, size, duration, and concurrency. Audio is ephemeral, is not attached to chat, and neither audio nor transcripts are logged. Signed-in users and public-chat visitors with valid scoped credentials may call these endpoints.

Web recording requires HTTPS or a secure localhost/loopback context. Missing configuration, permission denial, missing devices, and timeouts produce recoverable feedback. Remote/dual desktop modes use the cloud audio configuration; local-only mode uses its local configuration. Audio providers are excluded from the JSON-only desktop model gateway and external LiteLLM synchronization. macOS packages include a microphone purpose string and audio-input entitlement; native permission checks are still required for release.

Alembic revision `voiceaudio01` widens the model type constraint. Existing desktop SQLite databases apply the same upgrade during startup. Models and role assignments are preserved. Downgrade refuses to discard existing audio providers. Deployment requires updated backend/frontend; bundled desktop UI requires a client update.

### User permission for voice input

Enable **Voice input** in **System configuration → User management → Permission configuration** before a user can see the microphone or request transcription. It is disabled by default. Roles and teams can grant it; an explicit personal denial takes priority. Public visitors do not inherit the owner’s voice grant. Adding a speech model does not grant access to all users. Select the fourth model type, **Speech model**, and assign the **Speech to text** role.
