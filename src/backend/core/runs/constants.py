"""Run vocabulary, limits and timeouts shared by ChatRun owners.

Owner module for constants shared across ``core/runs``, ``core/chat``,
``orchestration``, ``features`` and ``personal_agent``. Only the standard
library may be imported here. Status and kind strings are persisted in
``chat_runs`` (CHECK constraint in ``core/db/models/chat_runs.py``); never
change their values. Environment variable names are documented deployment
settings; keep them unchanged.

Consumers read limits through the module (``run_constants.X``) so tests can
monkeypatch them.
"""

from __future__ import annotations

import os
import typing as _typing

# ── 取值词表 ─────────────────────────────────────────────────────────────

# Every ChatRun.status value; mirrors the chat_runs CHECK constraint and the
# frontend type in src/frontend/src/api/agentApi.ts. Used by ownership.py.
RunStatus = _typing.Literal[
    "pending", "running", "needs_attention", "completed", "failed", "cancelled"
]

# Statuses of a run that is still executing; filters live runs in runs/runtime,
# ownership, journal*, tool_effects, chat sequencer/steer_queue/recovery,
# orchestration admission, task_monitor and personal_agent.
LIVE_STATUSES: tuple[RunStatus, ...] = ("pending", "running")

# Terminal statuses the journal's finish transaction may write
# (journal_lifecycle) and the chat sequencer accepts as a final status.
FINISH_STATUSES: tuple[RunStatus, ...] = ("completed", "failed", "cancelled")

# Statuses of a run that has stopped, including runs paused for the user;
# used by ownership, runtime, event subscriptions, the chat worker,
# task_monitor (ended runs) and personal_agent session tools.
TERMINAL_STATUSES: tuple[RunStatus, ...] = (*FINISH_STATUSES, "needs_attention")

# Run journal phases recovery may resume before the model is called
# (journal_recovery).
RECOVERABLE_PRE_MODEL_PHASES = ("accepted", "claimed", "pre_model")

# Run journal phases recovery may resume after a replay-safe tool step
# (journal_recovery).
RECOVERABLE_TOOL_PHASES = (
    "tool_intent_replay_safe",
    "tool_result_committed",
)

# ChatRun.kind values (persisted in request_payload["kind"]).
KIND_PLAN_EXECUTE = "plan_execute"
KIND_PLAN_GENERATE = "plan_generate"
KIND_AUTONOMOUS_LOOP = "autonomous_loop"
KIND_PERSONAL_AGENT_TASK = "personal_agent_task"
KIND_AUTOMATION_PLAN = "automation_plan"
KIND_AUTOMATION_PROMPT = "automation_prompt"
KIND_BATCH_ITEM = "batch_item"
KIND_INTERNAL_JOB_AGENT = "internal_job_agent"
KIND_LEGACY_CHAT_STREAM = "legacy_chat_stream"

# Kinds that poll for cancellation themselves instead of being stopped by the
# chat worker (runs/runtime, runs/watchdog).
COOPERATIVE_KINDS: tuple[str, ...] = (KIND_PLAN_EXECUTE, KIND_AUTONOMOUS_LOOP)

# Run kinds that are not chat turns; recovery hands them to their own owners
# (journal_recovery).
NON_CHAT_RUN_KINDS = (KIND_PLAN_EXECUTE, KIND_PLAN_GENERATE, KIND_AUTONOMOUS_LOOP)

# Internal run kinds whose tools are bound to the run; recovery may stop them
# safely when orphaned (journal_recovery).
TOOL_BOUND_INTERNAL_RUN_KINDS = (
    KIND_PERSONAL_AGENT_TASK,
    KIND_AUTOMATION_PLAN,
    KIND_AUTOMATION_PROMPT,
    KIND_BATCH_ITEM,
    KIND_INTERNAL_JOB_AGENT,
    KIND_LEGACY_CHAT_STREAM,
)

# Orphaned run kinds recovery stops instead of resuming (journal_recovery).
SAFE_STOP_ORPHAN_KINDS = (*TOOL_BOUND_INTERNAL_RUN_KINDS, KIND_PLAN_GENERATE)

# Background run kinds hidden from chat surfaces: runs/runtime live lists,
# chat sidebar_status and evaluation, personal_agent proactive_probe.
BACKGROUND_RUN_KINDS = (
    KIND_AUTOMATION_PLAN,
    KIND_AUTOMATION_PROMPT,
    KIND_INTERNAL_JOB_AGENT,
    KIND_LEGACY_CHAT_STREAM,
)

# Event type that closes a run's event stream; written by runs/events/writer
# and the run owners, read by chat runtime and orchestration run loops.
TERMINAL_TYPE = "__terminal__"

# Event-log cursor meaning "from the very beginning of the log"
# (runs/events/store, runs/events/subscription, chat projection,
# personal_agent conversation/live).
EVENT_CURSOR_START = ""

# Recovery policies a tool may register (tool_effects/registry,
# tool_effects/intent_transactions).
RECOVERY_POLICIES = ("replay_safe", "reconcile", "never_replay")

# ── 限制与超时 ───────────────────────────────────────────────────────────

# Block time of one event-stream read in a follower (runs/events/subscription).
XREAD_BLOCK_MS = 5000

# SSE heartbeat interval of the run transport (api/transports/run_sse).
HEARTBEAT_INTERVAL_SEC = 15.0

# Time the chat worker waits for the model's first response (chat/runtime/worker).
FIRST_RESPONSE_TIMEOUT_SEC = 600.0

# Inactivity limit of a chat run (chat/runtime/worker); default of STALE_QUIET_SEC.
INACTIVITY_TIMEOUT_SEC = float(os.getenv("CHAT_RUN_INACTIVITY_TIMEOUT_SEC", "600"))

# Age after which the stale reaper inspects a run (runs/watchdog).
STALE_RUN_MAX_AGE_SEC = float(os.getenv("CHAT_RUN_MAX_AGE_SEC", "1800"))

# Interval of the stale-run reaper (orchestration/workers/run_recovery).
STALE_REAPER_INTERVAL_SEC = float(os.getenv("CHAT_RUN_REAPER_INTERVAL_SEC", "300"))

# Event-stream silence that marks a run stale (runs/watchdog).
STALE_QUIET_SEC = float(os.getenv("CHAT_RUN_STALE_QUIET_SEC", str(INACTIVITY_TIMEOUT_SEC)))

# Age after which the reaper stops a run regardless of activity (runs/watchdog).
HARD_MAX_AGE_SEC = float(os.getenv("CHAT_RUN_HARD_MAX_AGE_SEC", "21600"))

# Writer lease of a run owner (runs/ownership, chat/runtime, orchestration run loops).
RUN_LEASE_SECONDS = max(15, int(os.getenv("CHAT_RUN_LEASE_SECONDS", "90")))

# Lease renewal interval (runs/ownership).
RUN_LEASE_HEARTBEAT_SEC = max(1.0, RUN_LEASE_SECONDS / 3)

# Interval of the run recovery worker (orchestration/workers/run_recovery).
RUN_RECOVERY_INTERVAL_SEC = max(
    1.0,
    float(os.getenv("CHAT_RUN_RECOVERY_INTERVAL_SEC", "15")),
)

# Event offsets reserved per journal write (runs/events/writer).
OFFSET_RESERVATION = 64

# Longest delay before a cancel becomes visible to the chat worker and the
# event writer (chat/runtime/worker, runs/events/writer).
CANCEL_VISIBILITY_SEC = 0.25

# Upper bound of the "recent runs" window (runs/runtime).
MAX_RECENT_RUN_SECONDS = 86400
