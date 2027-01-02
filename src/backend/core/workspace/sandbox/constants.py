"""Constants shared across the sandbox domain: permissions, commands, providers.

Only the standard library and other ``constants`` modules may be imported here.
Every value below is a contract (stored, sent to the frontend or to a sandbox
controller) unless its comment says otherwise: move it, never edit it.

Not here on purpose:
- ``core/workspace/sandbox/path_rules/paths.py`` keeps ``WORKSPACE`` and ``RUNTIME_DIRNAME``:
  the script-runner image copies that file alone (``docker/sandbox/Dockerfile.script-runner``).
- ``core/workspace/sandbox/sessions/metadata.py`` keeps ``USER_ID_METADATA_KEY``: the
  OpenSandbox controller image copies that file alone.
- ``core/workspace/sandbox/runner/`` keeps its own values: it runs in the runner process.
"""

# ── Value vocabularies ───────────────────────────────────────────────────────

# Confirmation request kinds sent to the frontend and stored in pending confirmations;
# read by core/agent/tools/confirmation, core/agent/tools/permissions/service.py and the chat stream.
KIND_MYSPACE = "myspace"
# Confirmation kind for scheduled-automation changes (confirmation gate).
KIND_AUTOMATION = "automation"
# Confirmation kind for the design picker card (features/sites, chat stream).
KIND_DESIGN_PICK = "design_pick"
# Confirmation kind for a local shell command (core/agent/tools/permissions/service.py).
KIND_LOCAL_CMD = "local_cmd"
# Prefix of the confirmation kind for local path access, followed by the action.
KIND_LOCAL_PATH_PREFIX = "local_path:"
# Confirmation kind for a governed tool without a narrower kind.
KIND_TOOL_PERMISSION = "tool_permission"
# Prefix of a per-tool confirmation kind.
KIND_TOOL_PREFIX = "tool:"

# Confirmation ``op`` field shown on the card; tool_specs.py and project tools pass them.
OP_WRITE = "write"
# Confirmation op for an edit of an existing file.
OP_EDIT = "edit"
# Confirmation op for a delete; listed in DESTRUCTIVE_OPS below.
OP_DELETE = "delete"
# Confirmation op for running a local command (core/agent/tools/permissions/service.py).
OP_LOCAL_EXEC = "local_exec"
# Confirmation op for reading a local path (core/agent/tools/permissions/service.py).
OP_LOCAL_READ = "local_read"
# Confirmation op for writing a local path (core/agent/tools/permissions/service.py).
OP_LOCAL_WRITE = "local_write"

# User answers to a confirmation, sent by the frontend and stored with the decision.
DECISION_ALLOW = "allow"
# Allow, and remember the answer for the rest of the session.
DECISION_ALLOW_SESSION = "allow_session"
# Refuse the request.
DECISION_DENY = "deny"
# A design-picker option was chosen.
DECISION_CHOICE = "choice"
# The design picker was skipped.
DECISION_SKIP = "skip"
# Status returned when no interactive UI can answer (confirmation gate, ask-user tool).
STATUS_BLOCKED = "blocked_non_interactive"

# Account approval presets stored as ``tool_approval_mode`` in user metadata
# (permissions/approval.py, api/routes/v1/tool_approval.py).
APPROVAL_ASK = "ask"
# Preset 「替我批准」: auto-approve except DESTRUCTIVE_OPS.
APPROVAL_AUTO = "auto"
# Preset 「以我的身份直接跑」: no prompts and no OS confinement.
APPROVAL_FULL = "full"
# Every account approval preset, in display order.
APPROVAL_MODES = (APPROVAL_ASK, APPROVAL_AUTO, APPROVAL_FULL)
# 「替我批准」档下仍要停下来问的操作：删掉的东西找不回来，值得多按一次。
# Read by core/agent/tools/permissions/service.py against the confirmation op.
DESTRUCTIVE_OPS = frozenset({OP_DELETE, "cron_delete"})
# 本机命令的隔离范围完全由用户自己选的权限档决定，只有两种结果：
#   ``full``     —— 用户明确选了「以我的身份直接跑」，本次不加任何 OS 约束；
#   其余任何档   —— 一律进 OS 沙箱。宿主装不了后端、或这条策略在这个平台上执行不了，
#                   就把命令拒掉并说清原因，不存在「退化成只靠命令字符串把关」这条路。
# Read by core/agent/tools/permissions/service.py.
UNCONFINED_APPROVAL_MODES = frozenset({APPROVAL_FULL})
# 本机安全配置读不出来时用的记号档：不属于任何用户可选档位，落到最严格的一侧。
# Read by core/agent/tools/permissions/service.py.
FAIL_CLOSED_MODE = "fail_closed"

# Permission intent domains (PermissionIntent.domain, written to the audit log);
# declared by permissions/tool_specs.py and MCP permission specs, dispatched by
# core/agent/tools/permissions/service.py.
DOMAIN_LOCAL_PATH = "local_path"
# Intent domain of a local shell command.
DOMAIN_LOCAL_COMMAND = "local_command"
# Intent domain of a /myspace write.
DOMAIN_MYSPACE = "myspace"
# Intent domain that always asks for approval.
DOMAIN_APPROVAL = "approval"
# Intent domain that is always refused.
DOMAIN_DENY = "deny"

# Access action of a permission intent and intent of a classified local command
# (PermissionIntent.action, permissions/evaluator.py).
READ = "read"
# Write action; implies READ when matching session grants.
WRITE = "write"
# Execute action (local commands and jobs, permissions/tool_specs.py).
EXECUTE = "execute"

# What an intent does when no live UI can answer a confirmation (background runs,
# sub-agents, IM channel runs, scheduled automation). Declared per intent rather
# than assumed globally: refusing is right for host access the user never saw,
# but applying it to governance that previously passed through silently removes
# working capability from every headless run. PermissionIntent.on_no_ui.
FALLBACK_DENY = "deny"
# Pass through when no UI can answer (core/agent/tools/permissions/service.py).
FALLBACK_ALLOW = "allow"

# Local command classifier verdicts (permissions/models.py, evaluator.py).
ALLOW = "allow"
# Command is refused.
DENY = "deny"
# Command needs the user's confirmation.
CONFIRM = "confirm"

# Danger categories of the local command classifier (permissions/shell.py tables,
# settings panel via features/desktop/local/grants.py, core/agent/tools/permissions/service.py).
DELETE = "delete"
# Writing to an operating-system location.
SYSTEM_WRITE = "system_write"
# Network egress.
NETWORK = "network"
# Privilege escalation.
PRIVILEGE = "privilege"
# Reading the operating system's own credential store. An agent never needs it,
# and one such command hands over the desktop session token in plain text — the
# rest of the danger table is about damage, this one is about impersonation.
CREDENTIAL = "credential"
# Writing to a path outside the workspace and outside every granted folder.
#
# Not a configurable category: its disposition **is** ``Policy.out_of_scope``.
# It exists so the layer above can tell "ordinary write" from "write somewhere
# the user never authorized" — 「替我批准」is meant to wave through the former,
# and it used to wave through the latter too because nothing marked it.
OUT_OF_SCOPE_WRITE = "out_of_scope_write"
# A triggered danger category is recorded in ``EvalResult.reasons`` under this
# prefix. Callers that need to know *why* a command needs confirming read it
# back through ``danger_categories`` instead of matching the prose
# (permissions/models.py, evaluator.py).
DANGER_REASON_PREFIX = "danger:"
# Sane defaults. System writes and privilege escalation are hard-blocked by
# default; deletes and network egress ask for confirmation. Deployments may
# override every entry from the settings panel (ticket #07 AC). Read by
# permissions/models.py Policy.disposition_for.
DEFAULT_DANGER = {
    DELETE: "confirm",
    SYSTEM_WRITE: "block",
    NETWORK: "confirm",
    PRIVILEGE: "block",
    CREDENTIAL: "block",
}
# The configurable danger vocabulary, derived from the defaults above so the
# settings panel, its validation and the "allow everything" preset cannot drift
# apart from the classifier. Adding a category here is enough for all of them.
# Read by features/desktop/local/grants.py.
DANGER_CATEGORIES = tuple(DEFAULT_DANGER)

# Background command states still running (CommandTask.status); read by
# commands/store.py, commands/runtime.py and personal_agent/worker.
COMMAND_LIVE_STATUSES = ("starting", "running")
# Background command states that are final (commands/store.py, commands/runtime.py).
COMMAND_TERMINAL_STATUSES = ("completed", "failed", "cancelled", "unknown")

# Interpreter of a job launched without one. $PY_BIN is the bundled interpreter
# with the data libraries; plain python3 has none of them. Read by
# permissions/tool_specs.py and core/jobs.
DEFAULT_JOB_INTERPRETER = "${PY_BIN:-python3}"
# Job tool actions that start a process (tool_specs.py, core/jobs/tool_operations.py).
JOB_LAUNCH_ACTIONS = ("start", "resume")

# Snapshot job states stored in ``chat_sandbox_snapshot_jobs`` (opensandbox
# snapshot_store.py, snapshots.py).
SNAPSHOT_JOB_CREATING = "creating"
# Snapshot job that failed.
SNAPSHOT_JOB_FAILED = "failed"
# Snapshot states the OpenSandbox controller reports (opensandbox connection.py, snapshots.py).
SNAPSHOT_READY = "Ready"
# What we report for a snapshot the controller does not know (any more).
SNAPSHOT_MISSING = "Missing"
# Controller states a snapshot never leaves.
SNAPSHOT_FAILURES = frozenset({"Failed", "Error"})

# OpenSandbox metadata written at sandbox creation and read on adoption
# (providers/opensandbox: admin.py and instances):
# - hugagent-owner=backend  : distinguishes this service from other clients' sandboxes on OpenSandbox
# - hugagent-pool-kind=...  : "jupyter"; any other kind is a leftover and gets killed
# Design choice: no instance-id tag (process pid or hostname) — adoption is meant to
# share across instances; partitioning by instance would defeat the purpose. Chat-bound
# sandboxes carry no distinguishing tag either, and cannot: a sandbox handed out from
# the user idle pool is bound to a chat long after creation, while metadata is fixed at
# creation. 「这台容器有没有主」改问 session_registry 的反向索引 ``bound_session``。
METADATA_OWNER_KEY = "hugagent-owner"
# Value of METADATA_OWNER_KEY for sandboxes this backend created.
METADATA_OWNER_VALUE = "backend"
# Metadata key naming the pool a sandbox belongs to.
METADATA_POOL_KIND_KEY = "hugagent-pool-kind"
# Which skill layout a sandbox was created with. Mounts are fixed at creation, so
# adoption after an upgrade drops a sandbox built for another layout instead of
# handing it back. "object-mounts": skills are object-storage mounts at
# /workspace/.skills/{shared,own}, linked from /workspace/skills; older sandboxes
# bound a host directory read-only at /workspace/skills.
METADATA_SKILLS_LAYOUT_KEY = "hugagent-skills-layout"
# Current value of METADATA_SKILLS_LAYOUT_KEY.
METADATA_SKILLS_LAYOUT_VALUE = "object-mounts"
# Sandbox metadata key carrying the admission ledger token (opensandbox ledger.py, admission.py).
ADMISSION_TOKEN_KEY = "hugagent-admission-token"
# How execd receives its access token, and how callers present it (opensandbox execd.py,
# ownership.py, interactive.py, personal_agent/computer/sandbox.py). Names are execd's own.
EXECD_TOKEN_ENV = "EXECD_ACCESS_TOKEN"
EXECD_TOKEN_HEADER = "X-EXECD-ACCESS-TOKEN"

# ── Limits and timeouts ──────────────────────────────────────────────────────

# Lease of a background command owner; renewed every third of it (commands/store.py, runtime.py).
COMMAND_LEASE_SECONDS = 30
# Wake events kept per command topic (commands/events.py, subscription.py).
COMMAND_EVENTS_MAX = 512

# Admission ledger TTLs (opensandbox ledger.py, admission.py).
# A creator renews its slot well inside this window; a crashed one frees it.
CREATING_TTL_S = 60
# Bound and orphan slots outlive the readiness marker by a wide margin, so a
# ready ledger never has slots expiring underneath it (see ``READY_TTL_S``).
BOUND_TTL_S = 900
# Admission trusts the ledger only while a reconciliation finished this recently.
READY_TTL_S = 300
# Lifetime of the create gate taken while a sandbox is being created.
CREATE_GATE_TTL_S = 60

# HOME of the sandbox user (ubuntu) inside the OpenSandbox image. Who owns what in
# the sandbox, that user's uid included, is decided only in core/workspace/sandbox/ownership.py.
SANDBOX_HOME = "/home/ubuntu"
