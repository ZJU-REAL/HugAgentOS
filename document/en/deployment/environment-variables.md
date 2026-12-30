# Environment Variable Reference

> Last updated: 2026-07-28 ｜ [简体中文](../../zh-CN/deployment/environment-variables.md) ｜ Back to [Deployment Guide](README.md)

> This document is the full environment-variable reference for the Docker Compose deployment. The **No-Docker Quick Install** local-mode variables (`DEPLOY_PROFILE=local`, etc.) are written automatically by the installer; see [No-Docker Quick Install](quick-install.md) and the "No-Docker local mode" section at the end of `.env.example`.

This reference is sourced from `.env.example` and `src/backend/core/config/settings.py`, listing every environment variable by group. The backend reads the environment once at process startup (the `settings` singleton); `.env` / `.env.<ENV>` files are merged with the precedence "process env > env-specific file > base `.env`". `docker-compose.yml` injects `.env` variables into each container, and some variables carry additional compose-level defaults.

"Edition" column: **CE** = usable in the Community Edition; **EE** = tied to Enterprise Edition capabilities (see [Edition Comparison](../editions/overview.md) for the boundary). The default column shows the `.env.example` sample value or the in-code fallback (marked "code default").

## Core services and ports

| Variable | Default | Description | Edition |
|---|---|---|---|
| `BACKEND_PORT` | `3001` | Backend listen port + Docker port mapping; also becomes `PORT` inside the container | CE |
| `FRONTEND_PORT` | `3002` | Frontend nginx host port (80 inside the container) | CE |
| `INTERNAL_BIND_IP` | `127.0.0.1` | IPv4 address that every host port except the frontend's binds to (PostgreSQL, Redis, backend, OpenSandbox, LiteLLM, Milvus, Neo4j). To admit other machines, set an internal interface address and configure a firewall; see [Host ports and the Redis password](docker-compose.md#host-ports-and-the-redis-password) | CE |
| `VITE_API_BASE_URL` | (empty) | API base URL baked into the frontend JS bundle at build time; **leave empty to use the nginx `/api` proxy (recommended)** | CE |
| `MCP_OAUTH_PUBLIC_BASE_URL` | (empty) | Browser-visible API base for MCP OAuth callbacks; leave empty for the same-origin nginx/Vite `/api` proxy, or set a cross-origin base such as `https://app.example.com/api`. An HTTPS value also enables OAuth client ID metadata documents (CIMD); authorization servers must be able to reach it | CE |
| `ENVIRONMENT` | `dev` | Deployment environment name: prefixes object-storage keys (uploads, avatars, KB files, spaces, skills) and selects the `.env.<name>` file; falls back to `ENV` when unset. Keep the two equal when both are set | CE |
| `ENV` | `dev` | Runtime environment (dev / staging / prod); `prod` / `production` switches logs to JSON, otherwise colored text. Also used as the deployment environment name when `ENVIRONMENT` is unset | CE |
| `TZ` | `Asia/Shanghai` | Timezone for all containers | CE |
| `HOST_STORAGE_PATH` | `/var/lib/hugagent-storage` | Host absolute path of the storage directory, bind-mounted into backend/mcp at `/app/storage`; **required**, enforced by compose | CE |
| `HOST_REPO_PATH` | repo absolute path | Repository root on the host; used when the backend resolves compose-relative paths through docker.sock to rebuild sandbox images | CE |
| `DOCKER_GID` | `999` | Host docker group GID granting the backend container access to `/var/run/docker.sock` (find with `stat -c '%g' /var/run/docker.sock`) | CE |
| `COMPOSE_PROFILES` | CE Docker: `opensandbox` | Compose profile selection (`script_runner` / `opensandbox`, append `,mem0` as needed); must match `SANDBOX_PROVIDER` | CE |
| `COMPOSE_FILE` | (unset) | Compose overlay files; set `docker-compose.yml:docker/sandbox/compose.cube.yml` for CubeSandbox | CE |
| `MAX_REQUEST_SIZE` | `52428800` (code default, 50 MB) | Maximum request body size (bytes) for non-upload requests; file uploads follow the per-file caps in role/team/user permissions | CE |
| `DB_MIGRATION_RETRIES` / `DB_MIGRATION_RETRY_INTERVAL` | `20` / `2` (entrypoint defaults) | Startup migration retry count / interval (seconds) | CE |

### Logging and chat-run watchdog

| Variable | Default | Description | Edition |
|---|---|---|---|
| `LOG_LEVEL` | `INFO` | DEBUG / INFO / WARNING / ERROR / CRITICAL | CE |
| `LOG_TO_FILE` | `false` | Write an additional file log | CE |
| `LOG_FILE_PATH` | `/app/logs/backend.log` | File log path | CE |
| `LOG_FILE_MAX_BYTES` | `10485760` | 10 MB rotation per file | CE |
| `LOG_FILE_BACKUP_COUNT` | `5` | Rotated files kept | CE |
| `CHAT_RUN_INACTIVITY_TIMEOUT_SEC` | `600` | A run with no output for this long is declared stuck and marked failed | CE |
| `CHAT_RUN_MAX_AGE_SEC` | `1800` | Running runs older than this become zombie-check candidates (combined with the quiet threshold; actively streaming runs survive) | CE |
| `CHAT_RUN_REAPER_INTERVAL_SEC` | `300` | Watchdog sweep interval | CE |
| `CHAT_RUN_STALE_QUIET_SEC` | same as `CHAT_RUN_INACTIVITY_TIMEOUT_SEC` | An over-age run is only reaped after its event stream has been quiet this long | CE |
| `CHAT_RUN_HARD_MAX_AGE_SEC` | `21600` | Absolute lifetime ceiling—reaped even while producing output; a registered bounded human wait survives until its own deadline | CE |
| `HUMAN_INTERACTION_MAX_WAIT_SECONDS` | `7200` | Maximum wait for human-interaction tools such as `ask_user_question`, write confirmation, and design selection; only a real pending interaction keeps the normal 600-second inactivity watchdog alive | CE |
| `HUMAN_INTERACTION_STREAM_RECOVERY_GRACE_SECONDS` | `1800` | Extra reconnect/replay window retained after the maximum human wait; the ChatRun Redis Stream TTL is the sum of these two values | CE |

## Model access

| Variable | Default | Description | Edition |
|---|---|---|---|
| `MODEL_URL` | `http://your-model-host:3001/v1` | OpenAI-compatible primary model endpoint (**required**) | CE |
| `API_KEY` | `your-api-key` | Primary model API key (**required**) | CE |
| `BASE_MODEL_NAME` | `deepseek-chat` | Primary chat model name (**required**) | CE |
| `ENABLE_SUMMARY` | `true` | When off, titles fall back to message truncation | CE |
| `SUMMARY_MAX_ROUNDS` | `3` | Titles stop updating after this many rounds | CE |
| `OPENAI_API_KEY` / `OPENAI_API_BASE` | (empty) / `https://api.openai.com/v1` | Alternate direct OpenAI configuration (passed through by compose) | CE |
| `FOLLOWUP_ENABLED` | `true` (code default) | Follow-up suggestion generation | CE |

## Authentication and login

| Variable | Default | Description | Edition |
|---|---|---|---|
| `AUTH_MODE` | `session` | `session` (sign in at `/login`) / `remote` (external user center); any other value refuses to start | CE / remote is EE |
| `AUTH_API_URL` | (empty) | User-center API URL (remote mode) | EE |
| `AUTH_API_TIMEOUT` / `AUTH_RETRY_COUNT` | `5` / `2` | User-center call timeout (s) / retries | EE |
| `LOCAL_AUTH_ENABLED` | `true` (code default) | Local account system (sign-up / sign-in) | CE |
| `PASSWORD_MIN_LENGTH` | `8` (code default) | Minimum local-account password length | CE |
| `INVITE_CODE_DEFAULT_TTL_HOURS` | `168` (code default) | Default invite-code validity (hours) | EE |
| `CONFIG_TOKEN` | (**required**) | Token for the `/config` console, covering content management (`/v1/content/*` write APIs, `/v1/admin/*`) and system configuration (`/v1/config/*`, `/v1/models/*`, etc.); signed-in users with the `can_system_config` capability can also access it | CE |
| `EMAIL_SECRET_KEY` | (empty) | Encryption key for stored credentials such as email authorization codes; required in production and must stay unchanged across upgrades; without it only a development fallback key is used | CE |
| `PLUGIN_RESOURCE_SECRET_KEY` | (empty) | Encryption key for plugin resource credentials (such as browser sign-in state); falls back to `EMAIL_SECRET_KEY` when unset | CE |

> **Upgrade note (`ADMIN_TOKEN` removed)**: `ADMIN_TOKEN` has been removed and the `/admin` console merged into `/config`. Earlier versions encrypted email authorization codes and plugin resource credentials with `ADMIN_TOKEN` when `EMAIL_SECRET_KEY` was unset. If your deployment never set `EMAIL_SECRET_KEY`, set `EMAIL_SECRET_KEY` to your former `ADMIN_TOKEN` value **before upgrading**; otherwise previously stored email connection authorization codes cannot be decrypted and users must bind them again.

> **Upgrade note (mock authentication removed)**: `AUTH_MODE=mock` let requests without a login through as a development user, so it has been deleted. A deployment that still sets it refuses to start and says why. Before upgrading, set `AUTH_MODE` to `session` and make sure a local account exists (otherwise create one in `/config` with `CONFIG_TOKEN`). `AUTH_MOCK_*`, `SSO_MOCK_ENABLED` and `SSO_EXCHANGE_MODE` are no longer read and can be removed. `MOCK_SSO_APP_BASE` is now `LOGIN_APP_BASE`; Compose still picks up the old variable.

### SSO single sign-on (Enterprise Edition)

| Variable | Default | Description |
|---|---|---|
| `SSO_LOGIN_MODE` | (empty → `local`) | Login-page mode: `local` / `remote` |
| `SSO_TICKET_EXCHANGE_URL` | (empty) | code/ticket → userInfo+token exchange endpoint |
| `SSO_CALLBACK_PARAM` | `ticket` | Callback parameter name (`code` for OAuth2) |
| `SSO_LOGIN_PROVIDER_URL` | (empty) | Login provider endpoint returning `{data:{authorizeUrl}}` |
| `SSO_LOGIN_URL` | (empty) | 401 fallback redirect URL |
| `SSO_LOGOUT_URL` | (empty) | External logout endpoint |
| `SSO_TIMEOUT_SECONDS` | `5` | SSO call timeout (s) |
| `LOGIN_APP_BASE` | (empty) | Frontend address to return to after sign-in, such as `https://hugagent.example.com`; empty returns to the site that served the login page. Set it only when the frontend and the login page have different addresses |

### Session cookies

| Variable | Default | Description | Edition |
|---|---|---|---|
| `SESSION_STORE` | `redis` (compose default; code default `memory`) | Session store backend | CE |
| `SESSION_TTL_HOURS` | `8` | Session lifetime (hours) | CE |
| `SESSION_COOKIE_NAME` | `jx_session` | Cookie name | CE |
| `SESSION_COOKIE_SECURE` | `false` | Set `true` behind HTTPS in production | CE |
| `SESSION_COOKIE_HTTPONLY` | `true` (compose default) | Block JS access | CE |
| `SESSION_COOKIE_SAMESITE` | `lax` | CSRF protection | CE |
| `SESSION_COOKIE_DOMAIN` | (empty) | Cookie domain | CE |

### User feedback and GitHub Issues (Enterprise Edition)

These variables are deployment-level fallbacks for the GitHub binding under `/config` → Problem Review. Values saved by the console in `system_configs` take precedence. The token is only used server-side, and read APIs return a masked hint.

| Variable | Default | Description |
|---|---|---|
| `FEEDBACK_GITHUB_REPOSITORY` | (empty) | Target repository in `owner/repository` form |
| `FEEDBACK_GITHUB_TOKEN` | (empty) | Fine-grained PAT with Issues write access to the target repository |
| `FEEDBACK_GITHUB_API_URL` | `https://api.github.com` | GitHub REST API root; use the instance API URL for GitHub Enterprise |
| `FEEDBACK_PUBLIC_BASE_URL` | (empty) | Optional browser-facing API root (for example `https://app.example.com/api`) used for absolute feedback-screenshot links in Issues; when empty, `/api` is inferred from the current host |

## Database and Redis

| Variable | Default | Description | Edition |
|---|---|---|---|
| `DATABASE_URL` | assembled by compose as `postgresql://hugagent_user:${DB_PASSWORD}@postgres:5432/hugagent`; code fallback `sqlite:///./hugagent.db` | Primary DB connection string | CE |
| `DB_PASSWORD` | `hugagent_dev_password` (compose default) | PostgreSQL password (change in production) | CE |
| `SQLITE_FALLBACK_URL` | `sqlite:///./hugagent_dev.db` (code default) | SQLite fallback DB | CE |
| `DB_ECHO` | `false` | SQLAlchemy SQL echo | CE |
| `WORKER_THREADS` | `40` | Threads per process for blocking work; the database connection pool is derived from it. The former `DB_POOL_SIZE` / `DB_POOL_MAX_OVERFLOW` are retired and have no effect | CE |
| `DB_POOL_TIMEOUT` | `30` | Connection acquire timeout (s) | CE |
| `REDIS_URL` | `redis://redis:6379/0` (compose default) | Redis connection string; the password goes in `REDIS_PASSWORD` | CE |
| `REDIS_PASSWORD` | (empty; **required** by compose) | Redis password: the bundled Redis starts with it, the backend and MCP connect with it. Sent as is, no encoding needed; a password inside `REDIS_URL` takes precedence. Generate with `openssl rand -hex 32`; the CE initializer does so itself | CE |
| `REDIS_SOCKET_TIMEOUT` | `30` (code default) | Socket read timeout (s); must exceed the streaming XREAD BLOCK 5 s | CE |

## Storage

| Variable | Default | Description | Edition |
|---|---|---|---|
| `STORAGE_TYPE` | EE Docker: `s3`; CE / local: `local` | `local` / `s3` / `oss` / `obs` | Cloud storage: EE |
| `STORAGE_PATH` | `./storage` (fixed at `/app/storage` in containers) | Local storage root | CE |
| `S3_BUCKET` / `S3_REGION` / `S3_ENDPOINT` / `S3_ACCESS_KEY` / `S3_SECRET_KEY` | (empty) / `us-east-1` / … | S3 or compatible service | EE |
| `S3_CDN_DOMAIN` | (empty) | CDN-accelerated domain | EE |
| `OSS_ENDPOINT` / `OSS_BUCKET` / `OSS_ACCESS_KEY_ID` / `OSS_ACCESS_KEY_SECRET` / `OSS_KEY_PREFIX` | (empty) | Alibaba Cloud OSS | EE |
| `OSS_PRESIGNED_URL_EXPIRY` | `900` | OSS presigned URL lifetime (s) | EE |
| `PROJECT_FILE_CAPACITY_BYTES` | `209715200` (200 MB) | Total upload-type file cap per project | CE |
| `VISION_MAX_IMAGE_BYTES` | `20971520` (20 MB) | Vision-bridge per-image byte cap; larger images are rejected outright | CE |
| `VISION_CACHE_TTL_SECONDS` | `604800` (7 days) | Image-evidence cache TTL (key = image content + model + focus) | CE |
| `VISION_MAX_CONCURRENCY` | `4` | Max concurrent in-flight image reads | CE |
| `VISION_CALL_TIMEOUT_SECONDS` | `90` | Per-image read timeout (seconds) | CE |

## Knowledge base and file parsing

| Variable | Default | Description | Edition |
|---|---|---|---|
| `KNOWLEDGE_BASE` | (empty) | External KB backend: `dify` / `fastgpt` / `weknora`; leave empty or use `custom` for the built-in KB | EE |
| `DIFY_URL` / `DIFY_API_KEY` | `http://your-dify-host:3001/v1` / … | Dify knowledge-base API | EE |
| `DIFY_ALLOWED_DATASET_IDS` | (empty = all) | Expose only the listed datasets (comma / newline / semicolon separated) | EE |
| `FASTGPT_URL` / `FASTGPT_API_KEY` | `http://your-fastgpt-host:3000` / … | FastGPT knowledge-base API | EE |
| `FASTGPT_ALLOWED_DATASET_IDS` | (empty = all) | Expose only the listed FastGPT datasets | EE |
| `WEKNORA_URL` / `WEKNORA_API_KEY` | `http://your-weknora-host:8080` / … | WeKnora knowledge-base API | EE |
| `WEKNORA_ALLOWED_DATASET_IDS` | (empty = all) | Expose only the listed WeKnora knowledge bases | EE |
| `KB_DETAIL_CONTENT_MAX_CHARS` | `50000` (code default) | KB detail content truncation limit | CE |
| `MILVUS_URL` | `http://milvus:19530` | Vector DB shared by self-hosted KB and memory | CE |
| `MILVUS_TOKEN` | (empty) | Milvus auth token | CE |
| `RERANKER_URL` / `RERANKER_API_KEY` | (sample values) | Reranker service (OpenAI-compatible) | CE |
| `RERANKER_MODEL` | (empty = disabled) | Set a model name to enable retrieval reranking | CE |
| `FILE_PARSER_API_URL` | (empty) | External file-parsing (OCR / layout) service | CE |
| `FILE_PARSER_TIMEOUT` | `60` | Parsing timeout (s) | CE |
| `FILE_PARSER_LANG_LIST` | `ch` | OCR languages | CE |
| `FILE_PARSER_BACKEND` / `FILE_PARSER_PARSE_METHOD` | `pipeline` / `auto` | Parser backend and method | CE |
| `FILE_PARSER_FORMULA_ENABLE` / `FILE_PARSER_TABLE_ENABLE` | `true` / `true` | Formula / table parsing toggles | CE |
| `KB_MULTIMODAL_INDEXING` | `true` | Global switch: extract and index images found in documents (override per space with `indexing_config.multimodal_indexing`) | CE |
| `KB_ASSET_CAPTION_MAX_PER_DOC` | `200` | Cap on images described per document; the rest are indexed by their caption text only | CE |
| `KB_ASSET_CAPTION_BATCH` | `2` | Images submitted to the vision bridge per batch. The bridge's semaphore is process-wide (`VISION_MAX_CONCURRENCY`); submitting in small batches keeps bulk indexing from saturating it and queueing interactive image reads behind it | CE |
| `KB_ASSET_TEXT_MAX_CHARS` | `4000` | Length cap for the caption + OCR transcript stored in `text_content` (that field feeds the vector) | CE |
| `KB_ASSET_MIN_BYTES` / `KB_ASSET_MIN_EDGE_PX` | `4096` / `64` | Filter out layout noise such as icons and rules (the pixel check needs Pillow; without it only the byte floor applies) | CE |
| `KB_ASSET_URL_PREFIX` | `/api` | Prefix of the asset URLs written into chunk text; must match the frontend's `VITE_API_BASE_URL` | CE |

The Config console stores the URL, API key, and allowlist independently for
Dify, FastGPT, and WeKnora. Switching the backend loads that provider's own
settings instead of reusing the previous provider's address or dataset scope.
The environment variables above are provider-specific fallbacks used only when
the database has no value.

## MCP tools

| Variable | Default | Description | Edition |
|---|---|---|---|
| `MCP_HOST` | `mcp` (compose default) | MCP container hostname; set `127.0.0.1` for local debugging | CE |
| `MCP_MARKET_REVALIDATE_INTERVAL` | `21600` | Remote MCP marketplace snapshot revalidation interval in seconds (minimum `300`) | CE |
| `MCP_SELF_SERVICE_ALLOW_PRIVATE_NETWORK` | `false` | Allow users to add MCP endpoints on loopback, RFC1918, or IPv6 ULA addresses (including OAuth consent, marketplace submission, review re-check, and marketplace installs); enable only in trusted private deployments. Cloud-metadata/link-local ranges stay blocked, and users cannot submit private endpoints to the marketplace | CE |
| `INTERNET_SEARCH_ENGINE` | `tavily` (compose default) | Internet search engine: `tavily` / `baidu` / `langsearch` / `deepseek` | CE |
| `TAVILY_API_KEY` | (empty) | Tavily Search API key; required when Tavily is selected | CE |
| `BAIDU_API_KEY` | (empty) | Baidu search API key; required when Baidu is selected | CE |
| `LANGSEARCH_API_KEY` | (empty) | LangSearch Web Search API key; required when LangSearch is selected | CE |
| `DEEPSEEK_SEARCH_API_KEY` | (empty) | DeepSeek platform API key used for the Search API; required when DeepSeek is selected | CE |
| `INTERNET_SEARCH_COUNTRY` / `INTERNET_SEARCH_AUTO_PARAMETERS` | (empty) | Tavily country ranking preference (general only; omitted when unset) / automatic parameters | CE |
| `INDUSTRY_URL` / `INDUSTRY_AUTH_TOKEN` | (sample values) | Industry-chain information API | EE (industry tool) |
| `COMPANY_API_URL` / `COMPANY_AUTH_TOKEN` | (empty) | Company-profile API | EE (industry tool) |
| `BACKEND_INTERNAL_URL` | `http://backend:3001` | Internal address for MCP servers (e.g. site and browser tools) to call back into the backend; also the first probed candidate for background-job callbacks | CE |
| `FRONTEND_INTERNAL_API_URL` | `http://frontend/api` | Frontend nginx `/api` proxy on the compose network; second probed candidate for background-job callbacks | CE |
| `HOST_GATEWAY_API_URL` | `http://host.docker.internal:${FRONTEND_PORT}/api` (compose default) | Backend address through the Docker host gateway for sandboxes outside the compose network; third probed candidate for background-job callbacks | CE |
| `JOB_CALLBACK_URL` | (empty) | Manual override of the background-job callback base; no probing when set | CE |
| `BACKEND_INTERNAL_TOKEN` | (**required for internal service calls**) | MCP → backend callback token | CE |

## Sandbox

### Common

| Variable | Default | Description | Edition |
|---|---|---|---|
| `SANDBOX_PROVIDER` | CE Docker: `opensandbox` | `script_runner` / `opensandbox` / `cube` | CE / EE; Cube is EE |
| `SANDBOX_TOOLS_ENABLED` | `false` | Register the `bash` / `sandbox_put_artifact` / `sandbox_get_artifact` tools on the agent | CE |
| `SANDBOX_RUNNER_URL` | `http://hugagent-script-runner:8900` | script_runner sidecar address | CE |
| `SANDBOX_FILE_TRANSFER_TIMEOUT_S` | `120` | File transfer request timeout (seconds); does not limit command runtime | CE |
| `SANDBOX_IDLE_TTL_S` | `3600` | The one sandbox lifetime parameter (s, minimum 60, shared by every provider): server-side TTL, the idle reclaim threshold and the keepalive interval are all derived from it. A session idle beyond it is snapshotted, then released, and restored from the snapshot on the next turn | CE |
| `SANDBOX_ARTIFACT_MAX_BYTES` | `104857600` | Single switch for sandbox file size (100 MiB): fetch, auto-collected artifacts, push-in, and `/myspace` write-back share it | CE |
| `MYSPACE_WRITE_CONFIRM` | `true` (code default) | Sandbox writes to `/myspace` require out-of-band user confirmation | CE |

### OpenSandbox (shared by CE / EE)

| Variable | Default | Description |
|---|---|---|
| `OPENSANDBOX_DOMAIN` | `http://opensandbox:8080` | OpenSandbox server address |
| `OPENSANDBOX_API_KEY` | (**required**, at least 32 characters) | Shared by backend and controller; every sandbox's own access token is derived from it. CE initialization and the installers generate it. The controller does not start with an empty or short key; changing it means recreating existing sandboxes; never logged |
| `OPENSANDBOX_IMAGE` | `hugagent-opensandbox-custom:latest` (compose default; code fallback `opensandbox/code-interpreter:v1.0.2`) | Sandbox runtime image; the custom image pre-installs all project dependencies (`docker/sandbox/Dockerfile.opensandbox`) |
| `OPENSANDBOX_READY_TIMEOUT_S` | `90` | Maximum wait for sandbox readiness (s) |
| `OPENSANDBOX_REQUEST_TIMEOUT_S` | `120` | Per-HTTP-call timeout (s) |
| `OPENSANDBOX_PORT` | Full repository: `8910` (bound to `INTERNAL_BIND_IP`); CE: no mapping | Controller uses 8080 inside the network |
| `OPENSANDBOX_POOL_JUPYTER_MIN_IDLE` / `MAX_IDLE` | `.env.example` 1/3; compose defaults 2/3 | User session pool (historical setting name); CE minimum is 0 |
| `OPENSANDBOX_POOL_MAX_TOTAL` | CE: `4`; full: `20` | Deployment-wide sandbox capacity (all workers, warm, active and evaluation instances), enforced by the backend's shared admission ledger; read by the backend only |
| `OPENSANDBOX_CREATE_CONCURRENCY` | `4` | Concurrent creations sent to the controller; protects the Docker daemon |
| `OPENSANDBOX_ADMISSION_WAIT_S` | `30` | How long an interactive creation waits for a free slot (s); "capacity exhausted" is reported only after a fresh reconciliation |
| `OPENSANDBOX_USER_HEADROOM` | `2` | Slots pre-warm never takes (capped at capacity minus one) |
| `OPENSANDBOX_SNAPSHOT_ENABLED` | `true` | Snapshot persistence master switch (snapshot+kill when idle, restore on reconnect) |
| `OPENSANDBOX_SNAPSHOT_RETENTION_DAYS` | `7` | Snapshot retention (GC sweeps expired rows) |

### CubeSandbox (E2B-compatible MicroVM, Enterprise Edition)

| Variable | Default | Description |
|---|---|---|
| `CUBE_NODE_IP` | (must set) | Cube node IP (the cube-dns sidecar resolves `*.cube.app` to it) |
| `CUBE_API_URL` | `http://<node-ip>:38473` | Control-plane REST address |
| `CUBE_API_KEY` | (empty) | Control-plane auth (CubeSandbox default `e2b_000000`) |
| `CUBE_API_SANDBOX_DOMAIN` | `cube.app:38573` | Data-plane sandbox domain (port allowed) |
| `CUBE_TEMPLATE` | (**required**) | Sandbox template id |
| `CUBE_REQUEST_TIMEOUT_S` | `120` | Per-request timeout (s) |
| `CUBE_CA_BUNDLE` | (empty) | mkcert rootCA path inside the container (injected as `SSL_CERT_FILE`) |
| `CUBE_POOL_MIN_IDLE` | `2` | Warm-pool idle target; `<=0` disables |
| `CUBE_OWNER_TAG` | (empty = orphan sweep off) | Environment owner tag; must be unique per environment when sharing one cube node |
| `CUBE_SKILL_PREPUSH` / `CUBE_SKILL_PREPUSH_MAX_MB` / `CUBE_SKILL_PREPUSH_CONCURRENCY` | `true` / `20` / `3` | Skill tar-packaging prepush optimization |
| `CUBE_NODE_SSH_HOST` / `PORT` / `USER` / `KEY` | falls back to `CUBE_NODE_IP` / `22` / `root` / `/home/appuser/.ssh/cube_node_key` | SSH config for the admin "apply dependencies" remote template rebuild |
| `CUBE_NODE_SSH_KEY_HOST` | `/home/<user>/.ssh/id_rsa` | Host private-key path (mounted read-only by compose) |
| `CUBE_BUILD_CTX_DIR` / `CUBE_BUILD_IMAGE_TAG` / `CUBE_BUILD_REGISTRY` | `/opt/cube-build` / `hugagent-cube-sandbox:latest` / `127.0.0.1:5000` | Node build context / image tag / local registry |
| `CUBE_BUILD_WRITABLE_LAYER` / `CUBE_BUILD_CPU` / `CUBE_BUILD_MEMORY` | `8Gi` / `2000` / `4000` | create-from-image resource parameters |
| `CUBE_BUILD_EXPOSE_PORTS` / `CUBE_BUILD_PROBE_PORT` / `CUBE_BUILD_PROBE_PATH` | `49983,49999` / `49999` / `/health` | Template ports and probe |
| `CUBE_BUILD_TIMEOUT_S` / `CUBE_BUILD_REGISTER_TIMEOUT_S` | `1800` / `900` | Build / register timeouts (s) |

## mem0 memory system

| Variable | Default | Description | Edition |
|---|---|---|---|
| `MEM0_ENABLED` | `false` | Master switch; when `false` all memory paths short-circuit with zero overhead | CE |
| `MEM0_GRAPH_ENABLED` | `false` | L3 graph memory (requires Neo4j) | CE |
| `MEM0_EMBED_URL` / `MEM0_EMBED_API_KEY` | (must set) | Embedding service (OpenAI-compatible) | CE |
| `MEM0_EMBED_MODEL` | `qwen3_embedding_8b` | Embedding model name | CE |
| `MEM0_EMBED_DIMS` | empty | Optional target width; sent only when the endpoint supports `dimensions`, otherwise the probed native width is used. Applies only when no embedding model is configured in the admin console | CE |
| `MEMORY_MODEL_URL` / `MEMORY_API_KEY` / `MEMORY_MODEL_NAME` | fall back to the primary model | Dedicated extraction LLM (uses the primary model when unset) | CE |
| `MILVUS_URL` / `MILVUS_TOKEN` | `http://milvus:19530` / (empty) | Vector DB | CE |
| `NEO4J_URL` | `bolt://neo4j:7687` | Neo4j address | CE |
| `NEO4J_USERNAME` / `NEO4J_PASSWORD` | `neo4j` / `hugagent_neo4j_2026` (compose default) | Neo4j credentials | CE |
| `MEMORY_LAYERED_ENABLED` | `true` | Layered memory (L1 Profile / L2 Fact / L3 Graph); `false` reverts to flat mem0 | CE |
| `MEMORY_AUDIT_ENABLED` | `true` | Memory audit-table writes (compliance trail) | EE |
| `MEMORY_RETRIEVAL_BUDGET_MS` | `600` | Procedure vector-retrieval budget (ms); on timeout only the Profile is injected | CE |
| `MEMORY_BG_MAX_CONCURRENCY` | `8` | Background extraction / save concurrency cap | CE |
| `MEMORY_OUTBOX_LEASE_SECONDS` | `120` | Memory Outbox worker lease; expired work is reclaimable after a crash | CE |
| `MEMORY_OUTBOX_MAX_ATTEMPTS` | `5` | Maximum memory-write attempts before `quarantined` | CE |
| `MEMORY_OUTBOX_RETRY_BASE_SECONDS` | `5` | Outbox exponential-backoff base (s) | CE |
| `MEMORY_OUTBOX_POLL_SECONDS` | `1` | Idle Outbox worker poll interval (s) | CE |
| `MEMORY_EXTRACT_TIMEOUT_S` | `30` | Per-extraction LLM call timeout (s) | CE |
| `MEMORY_PROFILE_MAX_CHARS` | `1500` | L1 Profile character cap (compression beyond) | CE |
| `MEMORY_BREAKER_THRESHOLD` / `MEMORY_BREAKER_COOLDOWN_S` | `3` / `60` | Milvus circuit-breaker threshold / cooldown (s) | CE |
| `MEMORY_LLM_GATE_ENABLED` | `true` | Narrow-only write gate; explicit remember/verified correction bypass it, while timeout or malformed output retries/quarantines | CE |
| `MEMORY_GATE_TIMEOUT_S` | `10` | Write-gate LLM call timeout (s) | CE |
| `MEMORY_PROCEDURE_DEDUP_MIN_SCORE` | `0.9` | L2 pre-write near-dup threshold: cosine similarity at/above this reinforces the existing entry instead of appending | CE |
| `MEMORY_PROCEDURE_TTL_DAYS` | `365` | Lifetime (days) of strong / restated L2 rules | CE |
| `MEMORY_PROCEDURE_WEAK_TTL_DAYS` | `30` | Provisional lifetime (days) of weak L2 rules: they age out unless restated, at which point they are promoted to persistent | CE |
| `MEMORY_TTL_SWEEP_ENABLED` / `MEMORY_TTL_SWEEP_CRON` | `true` / `15 4 * * *` | Daily physical deletion of expired memories (already hidden from retrieval before deletion) | CE |

## Context compaction

When a conversation approaches the model's context window, the earlier history is summarised into a
handoff summary and the original history is replaced by "recent user messages + summary". There is
**one** compaction implementation, triggered at three moments: mid-turn (at each tool-calling step
boundary), pre-turn (the assembled history is already over the threshold), and post-turn (a
background pre-warm that does the work the next turn would otherwise do synchronously). All three
share the same trigger ratio and the same summarisation prompt, and every result is persisted as a
session checkpoint — so once a mid-turn compaction has run, later turns replay from the checkpoint
instead of pulling the raw history back in.

Occupancy is measured from the provider's real token usage where available, falling back to a byte
estimate only when it is not.

| Variable | Default | Description | Edition |
|---|---|---|---|
| `CHAT_COMPACT_ENABLED` | `true` | Master switch; when off, history is replayed in full and no checkpoint is produced or consumed | CE |
| `CHAT_COMPACT_TRIGGER_RATIO` | `0.9` | Trigger ratio: compact once occupancy exceeds `model window × this value`, capped at 90% of the window. Occupancy counts the request itself (system prompt + tool schemas + history) and never the model's output length — output headroom is the single 95%-usable-window allowance. **The runtime authority is the admin console's "System config → context → in-turn compaction trigger ratio"**; this variable is only the default | CE |
| `CHAT_COMPRESS_IN_TURN_RATIO` | (unset) | Deprecated alias, honoured only when `CHAT_COMPACT_TRIGGER_RATIO` is unset, so deployments that only ever tuned the in-turn knob keep their tuning | CE |
| `CHAT_COMPACT_TOKEN_LIMIT` | `0` | Absolute trigger threshold in real tokens; takes precedence over the ratio when `> 0`, and is likewise capped at 90% of the window | CE |
| `CHAT_COMPACT_RECENT_USER_MAX_TOKENS` | `20000` | Token budget of recent history kept verbatim after compaction: the longest tail of complete steps that fits; everything older goes into the summary | CE |
| `CHAT_COMPACT_SUMMARIZE_TIMEOUT_S` | `60` | Summarisation LLM call timeout (seconds) | CE |
| `CHAT_TOOL_RESULT_LIMIT` | `20000` | Per-tool-result character cap entering the context (the deterministic, model-free layer); the overflow is spilled by the offloader to `/workspace/.offload` in the sandbox, where the model can read it back on demand | CE |

## Edition, branding, and license

| Variable | Default | Description | Edition |
|---|---|---|---|
| `JX_EDITION` | `ee` (main repo default; `ce` in the CE-derived tree) | Edition facade: `ce` / `ee` | — |
| `BRAND_PRODUCT_NAME` | deployment brand in `.env.example`; code fallback `智能体平台` | Product display name | CE (changeable) |
| `BRAND_ORG_NAME` | (sample value) | Organization name | CE (changeable) |
| `LICENSE_KEY_PATH` | (empty) | License file path inside the container (Ed25519-signed, verified offline in-process); empty + non-enforcing = internal deployment with full features | EE |
| `JX_LICENSE_REQUIRED` | `false` | `true` = private-delivery mode: without a valid license all EE capability bits are off | EE |
| `LICENSE_GRACE_DAYS` | `14` | Post-expiry grace period (days); features stay on, probes alert | EE |
| `LICENSE_PUBLIC_KEY` | (empty = built-in key) | Verification public-key override (key rotation) | EE |

See the [License mechanism](../editions/license.md) for details.

## Miscellaneous (security, alerting)

| Variable | Default | Description | Edition |
|---|---|---|---|
| `CORS_ORIGINS` | compose default `http://localhost:3000,http://localhost:5173` | Allowed cross-origin sources | CE |
| `PROMPT_PROVIDER` / `PROMPT_DIR` / `PROMPT_INLINE_TEMPLATE` / `JX_PROMPT_CONFIG` | `filesystem` / (empty) | Prompt-source overrides (default: DB first, filesystem fallback) | CE |
| `HOME_SUGGESTIONS_ENABLED` / `HOME_SUGGESTIONS_CRON` / `HOME_SUGGESTIONS_TZ` | `true` / `45 4 * * *` / `Asia/Shanghai` | Switch and schedule of the nightly job that generates personal homepage questions; the job does nothing while the admin switch under Homepage content is off | CE |
| `HOME_SUGGESTIONS_MAX_USERS` | `500` | Users processed per night by that job, most recently active first | CE |

## Related source

| Feature | Files |
|---|---|
| Variable samples (deployment starting point) | `.env.example` |
| Centralized settings (single read point) | `src/backend/core/config/settings.py` |
| Compose-level injection and defaults | `docker-compose.yml`, `docker/sandbox/compose.cube.yml` |
| Sandbox provider selection | `src/backend/core/sandbox/`, `settings.py::SandboxSettings` |
| Memory settings | `settings.py::MemorySettings`, `src/backend/core/memory/` (service.py / pipeline.py) |
| Feedback GitHub configuration | `src/backend/edition_ee/services/system_config.py`, `feedback_service.py` |
| License / edition facade | `settings.py::LicenseSettings / EditionSettings` |


## Time and timezone conventions

Persistence, business calculations, and API event timestamps use UTC. ISO timestamp strings include an offset. Database connections explicitly use UTC independently of the host or container `TZ`; SQLite timestamps are normalized at the storage boundary.

Display and date filters use the application display zone (currently Asia/Shanghai). Scheduled tasks retain their configured timezone. `TZ` must not change the instant represented by stored events. Historical timestamps without offsets require source-specific verification, not a blanket eight-hour shift. Repairing legacy team file revisions (EE) requires verification of the cloud object and original content, a backup, and a separate maintenance operation.

## Browser automation plugin

[Configuration, runtime dependencies and usage](../modules/browser-automation.md).

Builtin MCP invocations, including browser automation, require the same `BACKEND_INTERNAL_TOKEN` in backend and mcp services. Generate a separate high-entropy value for each deployment and inject it through protected environment configuration. Never use example placeholders. The local desktop launcher provides its own invocation key.


## Application hosting and browser runtime

| Variable | Purpose |
|---|---|
| APPLICATION_DATABASE_URL | Dedicated database, non-superuser application_owner; never the platform database |
| APPLICATION_DB_PASSWORD | Dedicated database bootstrap credential; initialization only |
| APPLICATION_OWNER_DB_PASSWORD | Different URL-safe runtime credential; required by the hosting Compose overlay |
| APPLICATION_PROVISION_DATABASE_URL | Bootstrap-only administrator URL for initial owner provisioning; never set in backend runtime |
| BROWSER_DNS_RESOLVER_URL | Trusted HTTPS JSON DNS resolver for Fake-IP networks; private-address checks remain active |
| BROWSER_CHROMIUM_SANDBOX | Defaults true; known failures retry only in host-verified isolated containers |

Hosting remains opt-in. See [application deployment](../modules/application-hosting.md) and [browser deployment](../modules/browser-automation.md). Cloud site writes require shared Redis; missing or unavailable Redis rejects writes.

## Personal Agent (CE / EE)

| Variable | Use |
| --- | --- |
| PERSONAL_AGENT_ENABLED | Loads the module (default `false`). When off it registers no routes, background worker or channel routing |
| PERSONAL_AGENT_OPENSANDBOX_DOMAIN | Dedicated authenticated controller address |
| PERSONAL_AGENT_OPENSANDBOX_API_KEY | Separate controller credential; at least 32 characters |
| PERSONAL_AGENT_SANDBOX_MAX_TOTAL | Capacity of the Personal Agent computer controller (its own ledger); default 20 |
| PERSONAL_AGENT_IMAGE | Versioned graphical computer image |
| PERSONAL_AGENT_VOLUME_ROOT | Absolute host directory for dedicated persistent volumes |
| PERSONAL_AGENT_LOCAL_VOLUME_ROOT | Matching directory visible inside the backend |
| PERSONAL_AGENT_HEARTBEAT | `off` stops all heartbeat checks on this backend (default `on`); user settings stay |
| PERSONAL_AGENT_HEARTBEAT_DAILY_MAX | Maximum heartbeat checks for one agent in one day (default 48) |
| PERSONAL_AGENT_PROACTIVE_IDLE_MINUTES | Minutes without a check and without the user before an idle check (default 120, at most 720); `0` turns idle checks off |
| PERSONAL_AGENT_PROACTIVE_IDLE_DAILY_MAX | Maximum idle checks for one agent in one day (default 2) |
| PERSONAL_AGENT_PROACTIVE_ADMIT_PER_CYCLE | Checks one backend process admits in one scheduler sweep, every 15 seconds (default 15) |
| PERSONAL_AGENT_PROACTIVE_MAX_WAITING | Checks that may wait for the Router at one time, over all backend processes (default 40) |

With the module enabled, existing authenticated CE users can use Personal Agent. EE additionally checks the **Personal Agent** permission granted per user, role or team in the Config console (default off). Revoking that permission hides the entry and stops queued, scheduled and channel work. A persistent_sandbox license is not required. Both editions enforce ownership and action approvals.

See [Personal Agent](../modules/personal-agent.md). Use docker/personal-agent/compose.personal-agent.yml with the root Compose file and the personal-agent profile.

<!-- End Personal Agent settings -->

`PERSONAL_AGENT_CLI_SERVER` (EE): The backend address reachable from the cloud computer. Default: `http://backend:3001`. No credentials. When the sandbox runs on another server, use a reachable application address such as `http://<application private address>/api`.

`PERSONAL_AGENT_CLI_ALLOW_HTTP` (EE): Whether the cloud-computer CLI may reach the backend over plain HTTP. Default: `true` (suits private networks). Set `false` to require HTTPS.
