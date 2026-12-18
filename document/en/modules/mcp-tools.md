# MCP Tool System

> Last updated: 2026-08-26

HugAgentOS's tool ecosystem is built on [MCP (Model Context Protocol)](https://modelcontextprotocol.io): every category of external capability (internet search, web fetching, database queries, ...) is an independent MCP server, all running inside a dedicated `mcp` container that the backend reaches over the streamable-http transport. This design has three payoffs:

- **Server-level pluggability** — enabling/disabling a capability is one catalog entry or one toggle in the admin console, never a code change;
- **Failure isolation** — a crashed tool process is restarted by the launcher without touching the backend;
- **An open ecosystem** — administrators can plug in any third-party MCP server (stdio / HTTP / SSE), and end users can self-serve private remote MCP servers.

## Concurrent tool execution

Multiple MCP tool calls in one model response can execute concurrently through
AgentScope's concurrent batch executor. Regular, cloud gateway, and management
MCP tools use the same policy, without an additional platform concurrency limit.
Permission checks and write confirmations still apply to each call. Server-side
serialization and rate limits remain effective. The model must emit multiple
calls in one response to form a concurrent batch. Operations with dependencies
must execute in separate rounds.

## Architecture

```
                       ┌──────────────── mcp container (docker/Dockerfile, target mcp) ┐
                       │  extensions.mcp_servers._launcher (one child process per server)│
┌─────────┐  HTTP  ┌───┴────┐   :9100  retrieve_dataset_content (KB retrieval)│
│ backend │───────▶│streama-│   :9101  reserved (retired NL2SQL MCP)          │
│ (FastAPI│        │ble-http│   :9102  internet_search                        │
│  agent) │        │        │   :9103  unified Industry Knowledge Center (EE)│
└─────────┘        │        │   :9104  reserved (retired chart MCP)          │
     │             │        │   :9105  reserved (former report export MCP)   │
 Native MCP Client │        │   :9106  web_fetch                              │
  mcp_pool.py)     └───┬────┘   :9108  automation_task (automation plugin)    │
                       │        9109–9111 reserved (former office MCPs)       │
                       │        :9112  skill_manager                          │
                       │        :9118  database (one connector per data source, EE)│
                       └──────────────────────────────────────────────────────┘
```

The built-in registry, `src/backend/extensions/mcp_servers/registry.py`, declares installation placement, package names, and base ports. `_ports.py` applies desktop port offsets: both `core/config/mcp_config.py` (which builds the backend-side `http://mcp:NNNN/mcp/` URLs) and `extensions/mcp_servers/_launcher.py` (which binds those ports inside the container) read from it.

> Historical note: office-document editing and export (word / excel / ppt /
> pdf) have moved out of the `mcp` container into
> [agent skills](agent-skills.md) — the officecli-docx / officecli-xlsx /
> officecli-pptx family, which drives the `officecli` binary pre-installed in
> the sandbox, plus pdf-editing, which ships its own engine.
> `report_export_mcp` is retired, and port 9105 remains reserved. The
> automation plugin provides port 9108, while ports 9109–9111 remain reserved.

## Built-in MCP servers at a glance

| Server (directory) | Port | Tools | Edition |
|---|---|---|---|
| `retrieve_dataset_content_mcp` | 9100 | `retrieve_dataset_content` / `list_datasets` / `retrieve_local_kb` | Community CE |
| `internet_search_mcp` | 9102 | `internet_search` | Community CE |
| `ai_chain_information_mcp` | 9103 | 27 industry, enterprise, news, policy, report, patent, and technology tools | **Enterprise EE (Industry Knowledge Center plugin)** |
| `web_fetch_mcp` | 9106 | `web_fetch` | Community CE |
| `automation_task_mcp` | 9108 | `create_scheduled_task` / `list_scheduled_tasks` / `update_scheduled_task` etc. | Community CE (automation plugin) |
| `skill_manager_mcp` | 9112 | `search_marketplace` / `install_from_marketplace` / `register_skill` / `list_my_skills` / `submit_to_marketplace` / `delete_skill` | Community CE |
| `database_mcp` | 9118 | One `<prefix>__*` tool suite per data source (see database below) | **Enterprise EE** |

> Edition boundaries follow the
> [open-source and commercialization plan](../editions/overview.md). The
> Industry Knowledge Center plugin, which depends on industry data sources, and
> the database tools are Enterprise-only. The CE derivation pipeline physically
> removes the plugin's one self-contained MCP and 14 Skills, plus `database_mcp`
> and `features/datasources`, through `ce/manifest.yaml`. General-purpose tools ship in Community Edition.

### retrieve_dataset_content — knowledge-base retrieval (CE)

The retrieval entry point for knowledge-base RAG; one server exposes three tools:

- **`retrieve_dataset_content(query, dataset_id, top_k, score_threshold, search_method, reranking_enable, weights)`**: semantic/hybrid retrieval against external Dify knowledge bases;
- **`list_datasets()`**: lists every knowledge base (public + private) available to the current user, including names, descriptions and document lists, so the model can explore before retrieving;
- **`retrieve_local_kb(kb_id, query, top_k)`**: retrieval against the platform's self-hosted private knowledge bases.

It is the only **per-request** server: for each chat request the backend injects the allowed KB IDs, current user ID and reranker flag as **HTTP headers** (`X-Allowed-Dataset-Ids` / `X-Allowed-Kb-Ids` / `X-Current-User-Id` / `X-Reranker-Enabled`; see `core/llm/factory/build.py::_apply_runtime_kb_constraints`), and the server reads them from `ctx.request_context` to enforce multi-user isolation. See the [knowledge base module](knowledge-base.md).

### internet_search — web search (CE)

`internet_search(query, queries, max_results, topic, search_depth, include_raw_content)`
selects Tavily, Baidu, LangSearch, or DeepSeek through `INTERNET_SEARCH_ENGINE`, reading only the selected API key.
Supply either one `query` or up to four distinct `queries`. Queries run concurrently; results are interleaved
in input-query order and deduplicated by URL, with at most eight sources. The default is five;
set `max_results=8` for research. Sources are not filtered by language. Tavily receives a country preference
only when explicitly configured and `topic=general`; there is no implicit China preference.

Public information and technical research can use search directly. Internal business questions prioritize
the relevant internal authority. When snippets cannot support a key claim, use `web_fetch` to verify the
original page. Tavily supports topic, depth and raw content; LangSearch maps summary to content.
DeepSeek maps summary to content and `include_raw_content` to page content, limits each query to 128 characters
(`query_too_long`), restricts `topic=news` to the last 30 days with `after:` (dropping undated pages), and drops
rows with `rerank_score` below 0.5.

The single source list is `result.results`, with title, URL, content, available publication date, retrieval
time and matched query indices. Baidu's original date is preserved as `date_raw`; retrieval time never
substitutes for an unknown publication date. `content_truncated` marks clipped content; `results_limited`
marks known candidates omitted by the source cap. Unknown upstream truncation is null.
Partial query failures retain successful, citable sources with `status=partial` and per-query status;
all-query failure is an explicit error. A batch has a 45-second deadline including queueing and bounded
backoff. The search HTTP transport defaults to 50 seconds; explicit timeout configuration takes precedence.

`web_fetch` returns body text in `result`, requested and final URLs, title, retrieval time and truncation
metadata. Content defaults to 50,000 characters (allowed range 1–100,000). Downloads are capped at 2 MB
of decoded response bytes and are explicitly marked when truncated.

### Industry Knowledge Center plugin (Enterprise EE)

The Industry Knowledge Center is now a native marketplace plugin instead of an
unremovable static MCP. One installation adds one MCP server and 14 workflow
Skills. Enablement, updates, and removal follow the plugin lifecycle. On an EE
upgrade, the backend installs the plugin once and removes the old static MCP
row. If an administrator later uninstalls it, startup doesn't restore it.

The unified server exposes 27 high-value tools:

| Component | Tools | Capabilities |
|---|---:|---|
| `ai_chain_information_mcp` (9103) | 27 | 13 mature compatibility tools plus 14 workflows for chain discovery/briefing/competitiveness, enterprise screening/evaluation, policies, reports, patents, and technology roadmaps |

The unified MCP package owns its explicit tool functions, detailed Chinese
descriptions, fixed endpoint composition, and package-local `common.py`. It
doesn't rely on a centralized dynamic registry or a root-level industry
runtime module. It resolves `industry.url` and `industry.auth_token` through the existing
runtime configuration service. Administrators keep managing these values in
**System Configuration** or the plugin's administrator configuration panel.
The plugin declares no `required_secrets`, so regular users don't enter a URL
or token during installation.

Each new tool exposes flat parameters and a detailed agent-visible description
covering its use cases, inputs, output panels, and selection against adjacent
tools. The 14 new workflows return only `结果` (business results), optional
`未获取内容` (unavailable panels), and `结果说明` when truncation occurs. The
13 mature tools retain their established business response shapes. The EE
frontend provides the industry-chain Canvas, news lists, and company-profile
renderers. The CE derivation physically removes those renderers, the industry
API client, and related assets. User-added remote MCP tools use the generic JSON
card in CE, even when they reuse an EE tool name. Neither group exposes endpoint
paths, HTTP status, or execution counts to the agent's answer context.
Multi-endpoint workflows remain concurrent and preserve partial success under
a 25,000-character business-data limit.

In EE, the industry-chain Canvas reads stable node IDs preserved by
`get_chain_information`. Clicking a leaf node loads its related companies through
an authenticated backend endpoint protected by the `industry_tools` entitlement;
the browser receives company names, qualification tags, regions, establishment
dates, and registered capital without receiving the upstream URL or token. Agents
can use `ikc_screen_enterprises` for the same flow: omit all filters to page through
every company on the node, or provide region, age, capital, or label filters.
When the company panel opens, the map keeps a large scale and focuses the selected
leaf node with limited upstream context instead of shrinking to show every node.
Closing the panel restores the previous view. Expanding a branch focuses the newly
visible nodes so they stay inside the viewport. Each company row opens the
corresponding upstream company profile in a new tab.

The internal audit still records all 240 endpoints discovered in the web app,
but capability inventory, arbitrary endpoint invocation, region trees, generic
entity resolution, personal libraries, collections/subscriptions, report
workbenches, and upstream write operations are no longer exposed to agents.

### web_fetch — web page fetching (CE)

`web_fetch(url, extractMode, maxChars)`: fetches a URL and extracts its main content in `text` / `markdown` / `html` mode. The canonical pairing is "`internet_search` for URLs, then `web_fetch` for full text"; several search-oriented marketplace skills also use it to hit specialised search-engine URLs.

### automation_task — scheduled task management (CE)

Lets the agent maintain the current user's automations from a conversation: `create_scheduled_task` creates a task, `list_scheduled_tasks` / `get_scheduled_task` inspect tasks, `update_scheduled_task` changes the Cron expression, prompt and status, and `pause_scheduled_task` / `resume_scheduled_task` / `delete_scheduled_task` handle lifecycle actions. Identity is injected through the `X-Current-User-Id` request header, so the server only operates on the current user's tasks.

### skill_manager — skill management (CE)

Supports the capability center and skill-management plugins: `search_marketplace` searches the marketplace, `install_from_marketplace` installs a marketplace skill, `register_skill` registers a personal skill from an uploaded package, `list_my_skills` lists the current user's skills, `submit_to_marketplace` files a review submission, and `delete_skill` removes a personal skill. The service layer reuses skill permission checks and owner isolation in both CE and EE.

### database — database tools, one MCP per data source (EE)

Every data source an administrator adds under `/config` → **Database Tools** becomes its own MCP connector: an `admin_mcp_servers` row `db_<data source id>` (display name "数据库：<name>") pointing at the shared `database_mcp` process (9118), with an encrypted `X-Datasource-Id` header naming the data source. There is no master switch and no per-tool switch: enabling or disabling the data source enables or disables its connector, and deleting the data source deletes it. Only `features/datasources` writes these rows (startup reconcile plus every create/update/delete); migrations and catalog seeds never do. `database_mcp` talks to the databases directly through drivers (psycopg / pymysql / pymssql / oracledb thin mode / sqlite3, httpx for Elasticsearch), reads the data source configuration from the application database, and verifies the backend's signed invocation header.

Tool names are `<prefix>__<tool>`, where the prefix is the data source id (lower-cased, `-` replaced by `_`, at most 40 characters):

| Data source type | Tools |
|---|---|
| MySQL / MariaDB / PostgreSQL / SQL Server / Oracle / SQLite | `list_schemas`, `list_tables`, `describe_table`, `sample_rows`, `execute_sql`, `explain_query`, `get_business_context`; plus `execute_write_sql` when the read-only guard is off |
| Elasticsearch (`database` is the allowed index pattern) | `list_indices`, `get_mappings`, `search`, `esql`, `get_document`, `get_business_context` |

Read-only execution has two layers: sqlglot first rejects multi-statement and non-read SQL, then the statement runs in a read-only transaction where the database supports one (PostgreSQL, MySQL/MariaDB, Oracle; SQLite is opened with `mode=ro`) and is always rolled back. Statements time out after 30 s, results are capped at 1,000 rows (20 for samples) and about 60k characters. `execute_write_sql` appears only when the data source's read-only guard is off and is confirmed like a deletion: "ask each time" and "approve for me" both stop for the user, and only "fully open" and unattended entry points (scheduled tasks, IM channels) run it without asking. The platform writes this policy into the connector's `extra_config.tool_permissions`; it does not rely on the server's own tool annotations. `get_business_context` returns the business comments, value dictionaries and golden SQL from metadata governance.

When an admin exposes only some tables under "Available tables", the listing tools show only those tables, and every table a statement names (apart from its own CTEs) must be selected. System catalogs (`information_schema`, `pg_catalog`, `sys`, Oracle `ALL_*` and so on), cross-database names, user-defined table functions and functions that run SQL given as a string (`query_to_xml`, `dbms_xmlgen`) are refused. Tables read inside views or functions cannot be seen in the statement; for full isolation, grant the database account access to the selected tables only.

## A uniform server layout

Every built-in server follows the same directory convention:

```
extensions/mcp_servers/<name>_mcp/
├── server.py        # FastMCP instance + @mcp.tool() thin shims (arg tolerance, stdout→stderr)
├── impl.py          # business logic (lazily imported from server.py to keep startup light)
├── _selftest.py     # offline self-check: module imports, tool signatures
└── README.md        # run/debug notes
```

The shared layer (root of `extensions/mcp_servers/`):

| File | Responsibility |
|---|---|
| `_serve.py` | The common `main()` entry: `run(mcp, default_port)` picks stdio (local-debug default) or streamable-http (in-container) from `--transport`; HTTP mode binds `0.0.0.0` and disables DNS-rebinding protection (private Docker network) |
| `_launcher.py` | The mcp container's CMD: spawns one streamable-http child per server, prefixes stdout/stderr with `[server]`, restarts crashes with exponential backoff, and exits non-zero if any child crashes more than 5 times within 60s (Docker then restarts the whole container) |
| `registry.py` | Local, cloud, or dual installation; process or desktop gateway exposure |
| `_ports.py` | Deployment port mapping derived from the registry, including desktop offsets |
| `_common.py` | Shared helpers |

Two iron rules: **stdout is reserved for the MCP protocol** (business logs go to stderr; server.py wraps calls in `contextlib.redirect_stdout` as a backstop), and **be tolerant of malformed LLM-generated arguments** (e.g. auto-unpacking when a dict lands in a string parameter).

## Declaring citations from a tool (`__citations__`)

The platform's [citation system](chat.md) (evidence anchors) automatically extracts citable
items from every tool result before it reaches the model, allocates session-unique anchors
(`e1`, `e2`, …) and injects `cite_id` back into the result — **every tool is citable by
default**, with zero citation code. Extraction granularity, however, depends on the backend
recognizing your return shape, so when developing a new tool (in-house or MCP) follow this
priority order:

1. **Result should be citable with precise granularity → return a `__citations__` field
   in your JSON (recommended)**:

   ```json
   {
     "result": "…business payload…",
     "__citations__": [
       {"title": "Source title", "url": "https://…", "snippet": "key excerpt", "source_type": "internet"},
       {"title": "Second source"}
     ]
   }
   ```

   - Entry order matches the result body (`item_index` records the declared order);
   - `title` is strongly recommended (falls back to the tool display name); `url` /
     `snippet` / `source_type` are optional;
   - the middleware (`CitationAnchorMiddleware`) **adopts the declaration verbatim** and
     injects `"cite_id": "eN"` into each entry in place; the model copies the id as-is.
2. **Standard list shape → one registry line**: list-style tools returning
   `{"items": [{"title": …, "content": …}]}` just need an `items_paths` + field-alias
   entry in `core/llm/citations/hook.py::TOOL_SPECS` — per-item numbering with no
   tool code change.
3. **Do nothing → automatic fallback**: a generic heuristic finds the unique dict-array
   field at the top level (or one level under `result`) and numbers items; when nothing is
   recognizable the whole result becomes a single anchor.
4. **Operational tools (file writes / publish / CRUD receipts) → add to `SKIP_TOOLS`**:
   such results have no citation value; registering them avoids pointless anchor noise.

Note: `__citations__` and `cite_id` are **platform-level conventions**, not MCP protocol
fields; third-party MCP servers can use them too (just return JSON). Injection happens
before the result enters the model context and before persistence; the frontend tool cards
render `cite_id` as per-item chips that match the `[anchor text](cite:eN)` references in
the answer body.

## Backend client: native MCP lifetimes

The backend uses MCP SDK 2.3 `Client(mode="auto")` and AgentScope `ToolBase`. `client.py` owns transport authorization; `lifetime.py` owns SDK scopes and complete paginated discovery. HTTP calls reuse the same client throughout a run. STDIO sessions use exclusive leases scoped to the executing user, chat and configuration; successful sessions remain idle for 60 seconds, while failed or cancelled calls destroy them. There is no stable-connection switch or startup connection pool.

`callbacks.py` binds isolated text sampling and user elicitation to the active run. Resources, URI templates and prompts become permission-governed tools. Progress reaches the existing tool card. Structured results and resource links remain in tool metadata and model-facing output. SDK Tasks extensions are not available in 2.3.

MCP execution budgets exclude time waiting for user answers. Valid questions pause the current invocation; answering or cancelling a question resumes its remaining budget. Repeated or overlapping questions do not reset that budget. Other invocations keep independent timers. Existing human-interaction deadlines still apply, and cancelling a run clears pending questions. Invocation budgets bound SDK requests and HTTP reads; connection, write and discovery timeouts remain active.


## Unified tool-permission gateway

`core/llm/tool_permissions/` provides the run-scoped
`ToolPermissionRegistry` and `ToolPermissionMiddleware`. The registry is a
**governed-tool list**, not a mandatory declaration table:

- a tool absent from the registry keeps its existing behavior and passes
  through without a permission declaration;
- a registered tool is resolved before effects and real dispatch against local
  directory grants, dangerous-command policy, My Space write confirmation, or
  generic tool approval;
- an allowed call receives a short-lived ticket bound to its tool name, call
  id, argument hash, and spec key. The toolkit's final `call_tool()` checks
  it again, while the real Read/Write/Edit/Bash host boundary consumes its path
  or command constraints;
- a registered call that needs confirmation is denied in batch, sub-agent,
  plan, automation, channel, or other runs without a usable approval UI;
- progressively loaded plugins extend the same live registry before their MCP
  tools become dispatchable.

Native tools may opt in with
`ToolAssembly.append(function_tool(..., dispatch_spec=spec))`. The platform's
local-file, Bash, and My Space rules live in `builtin_tool_permission()`.
Native tools with neither an explicit spec nor a built-in entry pass through.

MCP rules come only from trusted platform/admin connection configuration; a
remote server cannot grant itself permission through tool annotations.
`tool_permissions` accepts per-tool `confirm` or `deny` rules. `allow` means
the tool stays outside the registry. `permission_default` accepts the same
values but should be used sparingly. Known persistent mutations in automation,
skill/plugin/agent management, and site publishing are registered by platform
code. For example:

```json
{
  "tool_permissions": {
    "query_records": "allow",
    "update_record": "confirm",
    "drop_database": "deny"
  }
}
```

Adding an ordinary query tool therefore needs no permission-code change; only
tools that should be governed need a registry rule.

## Registration: DB-driven config + catalog gating

The source of truth for MCP server configuration is the `admin_mcp_servers` table (ORM: `core/db/models/`), read through `core/capabilities/mcp/service.py::McpServerConfigService` with a 30-second TTL cache, using native client configuration (`transport / command / args / env / url / headers`). `core/config/mcp_config.py` remains as the URL builder for the built-in servers (first-deployment seeds).

Whether a server is **visible to the model** additionally passes through [catalog](catalog.md) gating: each entry in the `mcp` section of `core/config/catalog.json` corresponds to a server_id, and a server whose `is_enabled(id, "mcp_server")` is false will not be registered with the agent even if connected.

## System-config administrator-defined MCP servers

The `/config` system console's **MCP Tools → MCP Server Management** view maps to `api/routes/v1/admin_mcp_servers.py` (prefix `/v1/admin/mcp-servers`) and uses `CONFIG_TOKEN` or the `can_system_config` capability:

- **CRUD**: create/edit servers of any transport (`stdio` / `streamable_http` / `sse`), with `command+args` (stdio) or `url+headers` (HTTP/SSE), environment injection (`env_vars` literals + `env_inherit` from the host), icons and user-facing intros;
- **Probe-on-create**: `_probe_connectivity` performs a real connection; failures are rejected before persisting;
- **Toggle & ordering**: `POST /{id}/toggle` switches a server instantly (refreshing the catalog and the connection pool);
- **Secret protection**: HTTP header values are encrypted at rest and returned as `***`; secret-looking `env_vars` values are masked as well;
- **Test & reload**: `POST /{id}/test` re-probes a single server; `automatic cache invalidation` refreshes discovery on the next run.
- **Move to MCP Marketplace**: creates a credential-free marketplace snapshot
  from an existing remote HTTP/SSE MCP and disables the original global
  instance. The service then leaves the MCP server list and can be reviewed,
  edited, and installed globally from the marketplace. A token already
  configured on the source remains encrypted server-side as an
  administrator-managed credential for authorised installers; neither the
  marketplace record nor frontend responses contain its value.

Plugin-provided MCPs, such as the automation plugin's scheduled-task MCP, don't
appear in MCP server management. Their enablement and removal follow the plugin
lifecycle and are handled in plugin management.

## User self-service MCP (capability center)

Regular users can add remote MCP servers visible **only to themselves** (`api/routes/v1/me_capabilities.py`, prefix `/v1/me`):

- `POST /v1/me/mcp-servers`: add a private remote MCP over public HTTP or HTTPS using HTTP/SSE transports; the user entry point deliberately forbids stdio (no arbitrary command execution on the server), and DNS/IP validation blocks localhost, private, link-local, and reserved addresses; probe-on-create means unreachable endpoints are never persisted. HTTP is plaintext, so HTTPS remains recommended for production;
- `DELETE /v1/me/mcp-servers/{id}`: remove one's own private MCP.

Implementation reuses the same `admin_mcp_servers` table: `owner_user_id` = current user for owner isolation, auto-generated `umcp_<hex>` server IDs to avoid clashes. HTTP header values are encrypted with Fernet at rest and decrypted only at runtime. The feature is gated by the per-user `can_add_mcp` permission flag (open by default in the single-tenant Community Edition; granted per user by organisation admins in the Enterprise Edition — see [editions](../editions/overview.md)).

### Example: connect your own Baizhi Cloud Browser account

[Baizhi Cloud Browser (also known as CapyBrowser)](https://baizhibrowser.cloud/)
provides remote MCP tools for checking credentials and managing cloud browser sessions and profiles.
Users who already have a service account can use the private MCP connector to manage their own resources
without another plugin or backend changes. Cloud browser runs can incur service charges separately from model usage.

In the capability center, add a connector. If this option is unavailable, ask your administrator to check
the `can_add_mcp` permission. Use **Baizhi Cloud Browser** as the name, **Streamable HTTP** as the type,
and `https://capybrowser.app.baizhi.cloud/mcp` as the URL. Choose **Headers / Token** authentication
and enter this complete line in the headers field:

```text
Authorization=Bearer <YOUR_CAPY_API_KEY>
```

Replace `<YOUR_CAPY_API_KEY>` with your own complete key. This field separates the header name and value
with `=`; keep one space after `Bearer`. `Authorization=Bearer` alone is incomplete. Environment variable
placeholders are not expanded. The key passes through your HugAgentOS backend to the Baizhi service;
a private connector does not mean credentials remain only on your computer.

Adding the connector probes the endpoint and discovers tools. A failed probe does not save it.
After adding it, select the capability in a personal conversation and ask:

> Call browser_auth_check once. Report only success or failure, omit account details, and create no browser run.

The connector belongs to the current HugAgentOS user. Each user should connect their own authorized
Baizhi account. Application user isolation does not replace service authorization or turn one shared key
into independent cloud accounts. Before creating runs, confirm the account, charges, and task scope.
Only trusted MCP configuration held by the platform or administrator can set tool confirmation policies;
do not assume remote tool annotations provide that protection.

This MCP manages cloud resources. Page navigation and clicks require a separate compatible CDP client;
it does not switch HugAgentOS's shared Chromium plugin to a cloud browser. See the
[service setup and lifecycle guide](https://capybrowser.app.baizhi.cloud/docs/installation.md).

Deleting the connector, closing a chat, or quitting the client does not stop cloud runs. Before removing
the connector, stop only runs you created for this task and confirm `released`. If stopping fails, retain
the run identifier and handle it in the Baizhi console. The credential-only check above creates no run.
Related integration materials are maintained by [ctcbyzx](https://github.com/ctcbyzx/baizhi-cloud-browser);
report integration issues in the [issue tracker](https://github.com/ctcbyzx/baizhi-cloud-browser/issues).

## MCP marketplace

System marketplace governance lives at **`/config → MCP Tools`**. Matching Skill Management, the MCP server toolbar exposes two modal actions—MCP Marketplace and Listing Reviews—without another nested management tab. It lists and globally installs entries, reviews submissions, manages visibility, revalidates remote tools, suspends unsafe listings, and removes entries. It uses `CONFIG_TOKEN` or `can_system_config`.

The capability center's MCP marketplace uses the same listing-visibility model as the skill, sub-agent, and plugin marketplaces, including public listings and grants to selected users, teams, or roles. A marketplace listing stores only a **credential-free, reviewed version snapshot**. An administrator-published listing may retain administrator-managed credentials on its source `admin_mcp_servers` row; during installation the backend copies them into the user's private instance under encryption, without putting credential values in marketplace tables or frontend responses:

- Users can inspect tool names, input schemas, and risk level, then install a listing as a private MCP. If the marketplace auth policy is administrator-managed and all token fields are configured, the UI asks for no token. With installer-managed credentials, each user supplies a token or completes OAuth during installation.
- When users connect a private MCP in the capability center, they choose no auth, header / token, or OAuth. With OAuth they approve in a new tab (the client registers automatically through CIMD or DCR, or they can enter their own OAuth App and scopes under Advanced), and the tokens are encrypted on that private instance.
- Users can submit an already connected private MCP, track pending/approved/rejected state, and withdraw it before review. Instances installed from the MCP marketplace don't expose the submission action, and the backend rejects duplicate listing attempts.
- When creating a remote HTTP/SSE MCP in Config, administrators can check “Require Token/Auth” and select Token or OAuth. A token may be entered centrally or left blank: a centrally supplied token makes user installation credential-free, while a blank token requires every user to enter one; OAuth is completed by each user. For OAuth, administrators can first select “Check authorization server” to see PKCE, DCR, and CIMD support, then pick a client registration mode (see “OAuth client registration” below). If the first connection is unauthorized because no administrator credential was supplied, the listing can still be created and uses `per_install` tool discovery after user authentication. Remote MCPs are not globally active until installed from the marketplace. StdIO MCPs remain locally managed and must use the plugin marketplace for cross-environment distribution.
- Submitting an OAuth-connected private MCP records only the OAuth sign-in method and its scopes, never tokens, client information, or a client secret. If the submitter registered automatically, installers will too; if the submitter brought their own OAuth App, installers must as well until an administrator configures a shared one. The review dialog shows the authentication method.
- Administrators can edit a listing's name, summary, user introduction, category, tags, icon, and authentication policy, and can switch a non-curated listing between Token and OAuth (existing installations keep their old credentials until each user reinstalls). The policy explicitly selects no authentication, installer-provided credentials, or administrator-managed credentials. Administrator tokens are maintained only under Edit; the marketplace no longer exposes an “Update Global Credentials” action. Presentation changes and administrator-token updates propagate to existing installations. The reviewed endpoint, tool schemas, risk report, and version number remain version snapshots.
- Admin controls cover listing/delisting, user/team/role visibility, manual revalidation, soft deletion, and a security suspension kill switch. When manual revalidation confirms real tool drift, the previous snapshot is retained and a new patch version is published before installation resumes. If the original MCP connection row has been removed, revalidation falls back to the credential-free endpoint stored in the reviewed version and resumes installation when the snapshot still matches. Suspension immediately disables every installation derived from that listing, and lifting it restores those installations.
- Tool names and descriptions associated with deletion, execution, or mutation produce medium/high risk reports. High-risk installations require explicit confirmation.
- By default, the backend reconnects to each remote MCP every six hours and compares its tool-snapshot hash. Drift moves the listing to `changed` and pauses new installations until review; the periodic task detects drift but never accepts a new snapshot automatically. Configure the period with `MCP_MARKET_REVALIDATE_INTERVAL`.

A fresh deployment seeds five **platform-curated templates**. They appear in the marketplace but are never installed or enabled automatically:

| Listing | Install-time input | Notes |
|---|---|---|
| Amap MCP | Amap Web Service API Key | The encrypted key is injected into the `key` URL query parameter only at runtime; the marketplace URL never contains it. |
| Metaso Search MCP | Metaso API Key | Runtime configuration automatically builds `Authorization: Bearer …`. |
| GitHub MCP | Fine-grained PAT or OAuth App sign-in | GitHub's official remote MCP supports neither DCR nor CIMD. An administrator can configure one shared OAuth App in the marketplace editor so users only grant consent; otherwise each user enters their own Client ID/Secret. |
| GitLab MCP | Browser OAuth (recommended) or an access token with `mcp` scope | GitLab's official MCP is Beta; browser sign-in supports DCR, PKCE, and refresh tokens. Regular PATs may not connect. |
| Alibaba Cloud Observability MCP | A configured personal SSE endpoint | Configure AK/SK first in ModelScope Hosted, Function Compute, or another protected environment. The platform does not collect the cloud AK/SK directly. |
| Floo MCP | Floo API Key (`FLOO_KEY`) | Floo's official remote MCP at `https://api.getfloo.com/mcp` (streamable HTTP; OAuth also supported). Runtime configuration automatically builds `Authorization: Bearer …`. Floo lets agents build and run production web apps: hosting, Postgres, auth, scheduled jobs and storage. Write tools such as app creation and deploys require explicit confirmation at install. Docs: https://getfloo.com/docs/guides/mcp |

Curated templates use `per_install` discovery: marketplace details show representative official capabilities, while installation connects with that user's credential, discovers the concrete tool schemas, reassesses risk, and saves the result only on the user's private MCP. Templates with write operations, such as GitHub and GitLab, are pre-classified as high risk and require explicit confirmation.

### General authentication contract

Each marketplace version declares one or more methods in `auth_config`: `none`, `token`, or `oauth2`. `credential_mode` selects `installer` (each user) or `admin` (centrally managed) credentials. `auth_schema` only describes install-time fields injected into headers, query parameters, or a personal endpoint, and fields may be limited to specific methods. Older entries infer their effective policy from the authentication fields and administrator source credentials for backward compatibility.

When an administrator chooses centrally managed credentials during creation or marketplace editing, the backend verifies that the source server holds every required field. List and detail responses expose only `credentials_managed_by_admin=true`; installation reuses and re-encrypts those values server-side, never returning token contents. Selecting installer-provided credentials prevents marketplace installation from reusing the source token even when that token remains available for revalidation. Community submissions and platform-curated templates continue to require independent installer authentication and never reuse publisher credentials.

OAuth remote MCPs use protected-resource and authorization-server metadata discovery, Authorization Code + PKCE, state validation, RFC 8707 resource indicators, and the client registration mode described below. Public HTTP and HTTPS are accepted for the MCP endpoint, authorization metadata, and callback base; HTTP exposes authorization codes and tokens in plaintext and is intended only for controlled test environments. Access tokens, refresh tokens, client metadata, and expiry are stored only as an encrypted bundle on the concrete installation and are refreshed at runtime; they never enter marketplace snapshots.

#### OAuth client registration

Each OAuth listing obtains its OAuth client in one of these ways; in every case users only sign in and approve in a new tab:

| Mode | When | Behavior |
|---|---|---|
| Automatic (default) | The authorization server supports CIMD or DCR | Uses a client ID metadata document (CIMD) when the server advertises `client_id_metadata_document_supported` and this deployment has an HTTPS `MCP_OAUTH_PUBLIC_BASE_URL`; the `client_id` is `{base}/v1/mcp-market/oauth/client-metadata.json`. Otherwise uses dynamic client registration (DCR). |
| Dynamic registration only | The server advertises CIMD but cannot reach this deployment | Skips CIMD and always uses DCR. |
| Shared admin OAuth App | Neither is supported (GitHub, most enterprise IdPs) | An administrator registers one OAuth App with the callback URL shown in the form (`/api/v1/mcp-market/oauth/callback`) and enters its Client ID/Secret when creating or editing the listing. The credentials are encrypted in `mcp_market_oauth_clients` and used only by the backend to start authorization; each user still gets their own tokens. Curated templates support this too, and re-seeding keeps it. |

CIMD needs the authorization server to reach this deployment's HTTPS URL from its own network, so it is enabled only when `MCP_OAUTH_PUBLIC_BASE_URL` is HTTPS and is never derived from the request `Host`. The callback URL is fixed per deployment and no longer carries a `flow_id` query; the callback finds its login flow through the SDK-generated `state`. Administrator-published endpoints, including intranet addresses, keep the private-network allowance granted at install time for every install, authorization, and token-refresh request. Self-service endpoints reach private networks only with `MCP_SELF_SERVICE_ALLOW_PRIVATE_NETWORK`. When it is on, the same switch also applies to those MCPs' marketplace submission, review re-check, marketplace installs, and periodic revalidation, so an intranet MCP that can be connected can also be listed. Link-local and cloud-metadata addresses stay blocked.

Same-origin deployments automatically use `/api/v1/mcp-market/oauth/callback` on the browser origin. Cross-origin frontend/backend deployments must set `MCP_OAUTH_PUBLIC_BASE_URL` to the browser-reachable API base so callback URLs are never reflected from an untrusted Host header.

#### MCPs bundled in plugins

Plugin manifests rarely declare OAuth, so the plugin detail page sends each remote MCP one unauthenticated request and lists those that answer 401 under "Account connection". Each user signs in with their own account. Tokens are encrypted in `mcp_user_grants`, keyed by connector and user, so a plugin installed globally by an administrator never shares an account. If the provider doesn't support automatic registration, users can enter their own OAuth App. Sign-ins survive plugin upgrades, and end when the connector's address changes or the plugin is uninstalled.

User APIs live under `/v1/mcp-market` and cover browsing, details, private installation, submission, and withdrawal. For compatibility with existing clients, system-config management APIs retain the `/v1/admin/mcp-market` prefix, but they belong to `/config` authorization (`CONFIG_TOKEN` / `can_system_config`) and cover publishing, global installation, review, visibility, revalidation, suspension, and removal. To avoid remote-code-execution exposure, the marketplace accepts only remote `streamable_http` / `sse` MCP servers. Stdio capabilities should be distributed through reviewed plugins, where the plugin installation lifecycle controls their code and dependencies.

### Data boundaries

The marketplace uses four dedicated tables (plus `mcp_market_oauth_clients`, which holds only encrypted shared admin OAuth App credentials): `mcp_market_items` for listing metadata, `mcp_market_versions` for immutable tool snapshots, risk reports, and credential-free auth contracts, `mcp_market_submissions` for review snapshots, and `mcp_market_installations` to link versions to concrete instances. Headers, tokens, OAuth bundles, query keys, and personal endpoints never enter marketplace records. Community listings and curated templates authenticate each installer independently. Administrator-published token listings may read encrypted managed credentials from their source `admin_mcp_servers` row and re-encrypt them into the concrete installation, without ever exposing them to the frontend.

The user marketplace, authentication, and runtime refresh live in `core/` and CE routes. `/config` routes and `components/admin` remain EE-registered and are physically removed by the CE derivation manifest. The main tree uses the `mcpmkt01`–`mcpmkt04retire` migration chain; CE uses independent `ce_0003` and `ce_0004` migrations for the same core tables and retirement cleanup without importing `edition_ee`.

## Local debugging

Every server can run standalone outside the container (stdio transport by default):

```bash
# Run a single server over stdio (pairs with MCP Inspector etc.)
PYTHONPATH=src/backend python -m extensions.mcp_servers.internet_search_mcp.server

# Run over streamable-http (mimicking the in-container form)
PYTHONPATH=src/backend python -m extensions.mcp_servers.internet_search_mcp.server \
  --transport streamable-http --port 9102

# Offline self-check (imports, tool signatures)
PYTHONPATH=src/backend python -m extensions.mcp_servers.internet_search_mcp._selftest

# In-container liveness probe (lowest port started by the launcher)
curl -fsS http://localhost:9100/mcp/
```

Rebuild the container after changing MCP code:

```bash
docker-compose up -d --build mcp
```

## Source map

| Path | Description |
|---|---|
| `src/backend/extensions/mcp_servers/<name>_mcp/` | Individual MCP servers (server.py / impl / _selftest) |
| `src/backend/extensions/mcp_servers/_launcher.py` | mcp container entry: multi-process spawn + crash restart |
| `src/backend/extensions/mcp_servers/_serve.py` | Unified stdio / streamable-http entry point |
| `src/backend/extensions/mcp_servers/registry.py` | Installation placement, exposure, packages, and base ports |
| `src/backend/extensions/mcp_servers/_ports.py` | Deployment port mapping |
| `src/backend/core/llm/mcp/lifetime.py` | Native MCP client ownership and discovery |
| `src/backend/core/llm/mcp/manager.py` | MCPClient construction + bare tool-name restoration |
| `src/backend/core/llm/tool_permissions/` | Governed-tool registry, decisions, approval routing, and execution tickets |
| `src/backend/core/capabilities/mcp/service.py` | DB-driven server config service (30 s cache) |
| `src/backend/features/marketplace/` | Marketplace publishing, review, installation, visibility, and security controls |
| `src/backend/core/capabilities/mcp/oauth.py` | OAuth 2.1 login, SDK metadata discovery, encrypted token storage, and refresh |
| `src/backend/core/capabilities/mcp/plugin_oauth.py`, `user_grants.py` | Sign-in for plugin-bundled MCPs and per-user tokens |
| `src/backend/core/capabilities/mcp/oauth_client.py` | Fixed callback URL, CIMD client metadata document, and authorization-server inspection |
| `src/backend/features/marketplace/mcp_oauth_clients.py` | Client registration modes and shared admin OAuth Apps |
| `src/backend/features/marketplace/` | Periodic remote tool-snapshot revalidation and drift monitoring |
| `src/backend/core/config/mcp_config.py` | Built-in server URL builder (http://mcp:NNNN/mcp/) |
| `src/backend/core/config/catalog.json` | Capability catalog: MCP enable/disable seeds |
| `src/backend/api/routes/v1/admin_mcp_servers.py` | Admin custom-MCP API |
| `src/backend/features/datasources/` | Data source CRUD, `db_<id>` connector-row reconcile, driver engines, and tool definitions (EE) |
| `src/backend/api/routes/v1/me_capabilities.py` | User self-service private MCP / skill API |
| `src/backend/features/marketplace/api/mcp_marketplace.py` | User-facing MCP marketplace API |
| `src/backend/features/marketplace/api/admin_mcp_marketplace.py` | Admin MCP marketplace and review API |
| `docker/Dockerfile` (target `mcp`) | mcp container image (MCP runtime, plotting dependencies, and CJK fonts) |

Related docs: [Capability catalog](catalog.md) · [Agent skills](agent-skills.md) · [Knowledge base](knowledge-base.md) · [Editions & licensing](../editions/overview.md)
