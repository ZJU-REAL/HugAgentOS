# No-Docker Quick Install (Single Machine)

> Last updated: August 26, 2026 ｜ [简体中文](../../zh-CN/deployment/quick-install.md) ｜ Back to [Deployment Guide](README.md)

The simplest way to deploy, aimed at **personal single-machine trials** and **development experience**: one command installs everything, a terminal wizard sets the admin account and configures the model, then a single process starts the server and opens the browser. Zero **Docker, PostgreSQL, and Redis**.

Technical shape: a single uvicorn process (serving both the frontend static assets and the API) + SQLite + an in-process event log / ephemeral state + subprocess MCP / sandbox. All data lives under `~/.hugagent/`.

> ⚠️ **Positioning**: this is a **single-process, single-user** form built for personal trials and development. It is **not suitable for multi-user collaboration or production** — use [Docker Compose](docker-compose.md) for those. The two forms coexist and do not affect each other.

## When to use it

| Good for | Not for |
|---|---|
| Quickly trying it out on your own machine | Multi-user / team collaboration (in-memory sessions, single-writer SQLite) |
| Running the whole stack cheaply during development | Production (no container isolation, no HA) |
| No Docker environment, just want a taste | Persistent sandboxes, L3 graph memory, and other heavy capabilities |

## Prerequisites

| Item | Requirement |
|---|---|
| OS | Linux / macOS. On Windows, use the [desktop-managed local service](windows-deployment.md) for personal use; run this command-line installer inside WSL2 |
| Python | ≥ 3.11 |
| Node.js | ≥ 20 (the public installer builds the frontend locally) |
| Rust and Cargo | Required on Linux without a compatible prebuilt `ripgrep` wheel, including x86_64 systems with glibc earlier than 2.39 |
| OS sandbox | Linux requires `bubblewrap` (`bwrap`; installed automatically by the installer); macOS uses the system `sandbox-exec`; Windows runs commands at low integrity level and needs no extra install |
| Network | Access to the configured LLM API endpoint |

## Install

Run the public installer from any directory:

```bash
curl -fsSL https://raw.githubusercontent.com/ZJU-REAL/HugAgentOS/main/install.sh | bash
```

The installer will:

1. Verify Python ≥ 3.11, Node.js ≥ 20, npm, Git, and Rust when the Linux platform must build `ripgrep` from source;
2. Clone or fast-forward HugAgentOS at `~/.hugagent/source`;
3. Detect and install `bubblewrap` on Linux, or verify the system `sandbox-exec` on macOS; installation fails when the sandbox backend is unavailable instead of falling back to raw execution;
4. Detect optional LibreOffice and, when it is missing, explain the unavailable features and ask whether to install it; skipping it or a failed install doesn't block the remaining features;
5. Create a virtual environment at `~/.hugagent/venv` (using [uv](https://github.com/astral-sh/uv) when available, or `python -m venv` otherwise), and rebuild an incomplete environment left by an interrupted run;
6. Install `requirements.txt`, the `hugagent-server` console command, the built-in Agent Skills Python and Node.js dependencies, and optional local knowledge-base dependencies;
7. Build the frontend at `src/frontend/dist`;
8. Enter the interactive first-run wizard.

> Add the command to your PATH for daily use: `export PATH="$HOME/.hugagent/venv/bin:$PATH"`.

## First-run wizard (onboard)

The wizard runs entirely in the terminal, in order:

**Step 1 · Admin account** — a fresh CE data directory creates exactly one local administrator. The initial username and password are both `admin`, and the password must be changed on first sign-in. The login page has no registration function, and the backend rejects registration requests as well.

**Step 2 · Model** — pick a preset provider (DeepSeek / OpenAI / Moonshot / Qwen / Ollama) or a custom OpenAI-compatible endpoint, and fill in `base_url` / model name / `api_key` / context window. The context window defaults to a conservative 32,768 tokens and is stored as `context_length`; set it to the model endpoint's real supported value. The wizard **tests connectivity once** (a real call to `/chat/completions`) and reports failure immediately so you can reconfigure. The configured model is assigned to every chat role (main agent, summarizer, follow-up, planning, code execution, etc.).

The chat model is assigned to all 7 chat roles at once. Two more model types can be configured separately (both skippable):

**Step 2b (optional) · Index / embedding model** — powers the **self-built vector knowledge base** retrieval and L2 memory vectorization. Provide an embedding endpoint (`base_url` / model name / `api_key`). You may press Enter to skip, but both the knowledge base and persistent memory remain disabled until an embedding provider is configured and assigned to the embedding role under Settings → Model Services. Vector storage uses embedded **Milvus Lite** (a single file at `~/.hugagent/milvus.db`, no server required).

**Step 2c (optional) · Reranker model** — re-ranks KB hybrid-search results for sharper retrieval. Provide a reranker endpoint (`base_url` / model name / `api_key`); press Enter to skip (retrieval still works, just without re-ranking).

> HugAgentOS provides chat roles (main agent / summarizer / follow-up / memory / planning / code execution — all share the chat model above) + embedding + reranker. Onboard covers all three types; after logging in you can also assign a different model per role under Settings → System → Model Services.

**Step 3 · Plugin initialization** — a fresh installation automatically
installs and enables `automation` (scheduled tasks), `skill-manager` (skill
management), and `sites` (conversational site-building). Users don't need to
install them from the plugin marketplace after signing in. Installing `sites`
also provisions the React site-building template. After the first bootstrap,
users can still disable or uninstall these plugins; later restarts don't
restore a plugin that a user deliberately removed.

**Step 4 (optional) · File parser** — parsing uploaded PDFs / scanned documents needs an external parser service (MinerU-compatible); enter its API URL to enable it (written to `file_parser.api_url`), or press Enter to skip. Excel / CSV / PPTX / text parse in-process and need none of this.

**Step 5 (optional) · Internet search** — agent web search needs a search
engine key. Select `tavily` (default), `baidu` (Qianfan AppBuilder),
`langsearch`, or `deepseek`, and enter the API key for the selected engine. Press Enter to
skip this step. You can also configure it later under **Settings → System →
Service Config**.

At the end the wizard prints a **host-capability summary** (whether Node.js, pandoc, and LibreOffice are present, gating React site-building, Word conversion, and PPT/Word online previews), then starts the server and opens `http://127.0.0.1:3001/`.

> **Warning:** The server listens on `127.0.0.1` by default. If the server must
> accept remote connections, run
> `hugagent-server serve --host 0.0.0.0 --port 3001 --no-browser`, and configure a
> strong administrator password, a firewall, and HTTPS first. Don't expose the
> service directly on an untrusted network.

### Non-interactive install (automation / CI)

`onboard` accepts bypass flags for scripted installs:

```bash
hugagent-server onboard \
  --username admin --password '<strong-password>' \
  --model-base-url https://api.deepseek.com/v1 \
  --model-api-key '<your-key>' --model-name deepseek-chat \
  --model-context-length 32768 \
  --embed-base-url https://<embed>/v1 --embed-model bge-m3 --embed-api-key '<key>' \  # optional, index/embedding model
  --reranker-base-url https://<rerank> --reranker-model bge-reranker --reranker-api-key '<key>' \  # optional, reranker model
  --plugins automation,skill-manager,sites \  # comma-separated slugs / all / none / default
  --file-parser-url http://<parser-service>/parse \  # optional, PDF/document parsing
  --no-serve            # do not auto-start the server after init
# optional: --no-test skips all model connectivity checks
```

## Daily use

```bash
hugagent-server            # initialized → start server and open browser; not initialized → enter the wizard
hugagent-server serve      # start explicitly (--host to change bind address, --port to change port)
hugagent-server onboard    # re-run the wizard / change configuration
hugagent-server doctor     # environment self-check (Python version, port availability, data dir, frontend build, deps, …)
```

## Data directory

All state lives under `~/.hugagent/` (override the location with the `HUGAGENT_HOME` environment variable):

| Path | Contents |
|---|---|
| `data.db` | SQLite database (business data, accounts, model config, system config, …) |
| `storage/` | Local file storage (My Space, artifacts, etc.) |
| `workspace/` | Sandbox working directory (where code execution writes files, replacing the in-container `/workspace`) |
| `venv/` | The virtualenv created by the installer |
| `node/` | Local Node.js packages and Chromium used by PPT and PDF Agent Skills |
| `logs/` | Backend logs |

> To uninstall, delete the `~/.hugagent/` directory (this removes all data).

## Capability boundaries

The no-Docker single-machine mode is built to be lightweight. Here is how it differs from the Compose form, grouped as "works out of the box / needs extra conditions / unavailable."

**Works out of the box**
- **Core chat + ReAct tool orchestration + plan mode + reconnect replay + citations.**
- **Code execution (bash / Python)**: runs as a host subprocess, confined by the operating system's own sandbox — `bubblewrap` on Linux, `sandbox-exec` on macOS, a low-integrity process on Windows. Every permission preset except *Full access* is sandboxed: writes are limited to the workspace and the folders you authorized, `.git` inside a writable root stays read-only, this program's own data directory (conversations, credentials) cannot be read, and scratch space is private to the command. Setting the *network* category to *block* also cuts the command off the network on Linux and macOS. When the backend is unavailable, or the platform cannot enforce the whole policy, the command is refused with the reason instead of degrading to raw execution. Native file tools use the same read/write policy, and the workspace lives at `~/.hugagent/workspace/`. This remains a single-user local profile, not multi-tenant container isolation.
- **Built-in skills** (the 5 word / excel / ppt / pdf editing skills): synced into the workspace at install time so the sandbox can run their scripts directly.
- **Built-in tool MCPs**: internet search / web fetch / KB retrieval, etc. — the servers run fine (some need a configured external service or key to return data, see below).
- **Data visualization (charts)**: the installer installs matplotlib; works once present.
- **Projects / My Space / artifacts / data canvas / scheduled automations (created & fired from the UI) / docs & prompts**: all work on SQLite + local storage.
- **Self-built vector knowledge base**: backed by embedded **Milvus Lite** (a single file, no server), **dense-only** retrieval; requires configuring an embedding model during onboarding. For stronger hybrid retrieval, point `MILVUS_URL` at a real Milvus server (switches back automatically).
- **L2 vector memory**: the installer includes mem0 and Milvus Lite and enables the memory runtime by default. Persistent memory and automatic writes default to on after an active embedding provider is assigned; without one, both the frontend and backend prevent enabling memory.

- **Automation / skill-authoring / site-building plugin capabilities**:
  `automation`, `skill-manager`, and `sites` are installed and enabled by
  default on a fresh installation. Users don't need to visit the plugin
  marketplace. Startup verifies their MCP tool lists, and local MCP addresses
  use `127.0.0.1`.

**Needs extra conditions**
- **React project build for conversational site-building**: supported once the `sites` plugin is installed — onboard provisions the React template into `~/.hugagent/site-template/` and runs `npm install` on first build. **Requires host Node.js ≥ 20 + npm**; without it only hand-written static sites are possible. The build chain's `/workspace` paths are parameterized to the local workspace (static sites match the Docker form).
- **Office document conversion and preview**: PPT/Word online previews and Office-to-PDF conversion require LibreOffice. When it is missing, the one-command installer explains the impact and asks whether to install it. Skipping it doesn't affect document generation, downloads, or other core features. For non-interactive installs, set `HUGAGENT_INSTALL_LIBREOFFICE=1` to install it automatically or `0` to skip it explicitly. Other Word conversions also use `pandoc`, and Excel read/write still uses openpyxl.
- **PDF / Word file parsing on upload**: PDF needs an external parser service (set its API URL in onboard Step 4, or `FILE_PARSER_API_URL`); Word needs host `pandoc` / `libreoffice`. Excel / CSV / PPTX / text parse in-process and work out of the box.
**Unavailable**
- **L3 graph memory**: needs Neo4j, no embedded substitute.
- **Persistent sandbox / online sandbox-dependency rebuild**: depend on Docker; unavailable in local mode (degrades gracefully, no impact on the rest).

**Other**
- **Single user / single process**: sessions live in memory, so a process restart requires logging in again; SQLite does not support concurrent multi-worker writes — **do not** start with `--workers>1`.
- **Upgrade limitation**: SQLite uses `create_all`, which only creates missing tables and does not alter existing table structure; a cross-version column change requires exporting data and rebuilding.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Startup reports the port is in use | `hugagent-server serve --port <other-port>`; or run `hugagent-server doctor` first to check |
| The page shows JSON instead of the app | Frontend not built: `cd src/frontend && npm run build`, or set `FRONTEND_DIST_DIR` to a built `dist` |
| Login reports the model is unavailable | Re-run `hugagent-server onboard` to reconfigure the model (the wizard tests connectivity) |
| Startup logs repeatedly report `AllocTimestamp` / `Method not implemented` | Stop the service and rerun the public one-command installer. The installer reconciles PyMilvus and Milvus Lite to compatible versions without deleting `~/.hugagent/milvus.db`. |
| Want to switch model / change config | Re-run `hugagent-server onboard`, or log in and adjust under Settings → System → Model Services / Service Config |
| PPT/Word preview reports that LibreOffice isn't installed | Re-run the one-command installer and choose to install it when prompted. On Debian/Ubuntu, you can instead run `sudo apt-get update && sudo apt-get install -y libreoffice-impress libreoffice-writer libreoffice-calc`, then restart HugAgentOS. |
| bash reports a missing OS sandbox runner | Install `bubblewrap` on Linux (`sudo apt-get install bubblewrap` on Debian/Ubuntu), then restart. Until it is installed, every preset except *Full access* refuses host commands outright — by design, rather than running them unconfined. |
| bash reports that this system cannot enforce the policy | The preset asks for isolation beyond what this platform provides — the Windows low-integrity sandbox cannot cut the network without administrator rights. Relax the corresponding setting (for example move the *network* category from *block* back to *confirm*), or use a platform that offers the capability. |
| Skill execution repeatedly reports `fork: Resource temporarily unavailable` | Stop the current service, rerun the public installer to upgrade, and start `hugagent-server` again. If an older version left child processes behind, inspect processes owned by the current user and, when needed, sign out of the login session before retrying. |
| Is the environment ready | `hugagent-server doctor` runs a one-shot self-check |

## Related source

| Feature | File |
|---|---|
| Installer | `install.sh` |
| CLI (onboard / serve / doctor) | `src/backend/cli.py` |
| Local-mode switch | `src/backend/core/foundation/config/settings.py` (`DeploySettings`, `DEPLOY_PROFILE=local`) |
| Frontend static hosting + `/api` bridge | `src/backend/api/local_hosting.py` |
| MCP / sandbox subprocess supervision | `src/backend/core/foundation/infra/local_runtime/` |
| In-process event log / ephemeral state | `src/backend/core/runs/events/`, `src/backend/core/foundation/infra/ephemeral.py` (enabled by leaving `REDIS_URL` empty) |
| Built-in MCP catalog seed | `src/backend/core/capabilities/mcp/builtin_servers.py` (`seed_builtin_mcp_servers_if_empty`) |
| Environment variables | [environment-variables.md](environment-variables.md) (the "No-Docker local mode" section) |
