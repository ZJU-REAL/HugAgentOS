"""Run vocabulary, limits and timeouts shared by ChatRun owners.

Owner module for constants shared across ``core/runs``, ``core/chat``,
``orchestration``, ``features`` and ``personal_agent``. Only the standard
library may be imported here. Status and kind strings are persisted in
``chat_runs`` (CHECK constraint in ``core/foundation/db/models/chat_runs.py``); never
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

# Statuses of a run that is still executing; filters live runs in runs, the chat
# sequencer, steering and compaction,
# orchestration admission, task_monitor and personal_agent.
LIVE_STATUSES: tuple[RunStatus, ...] = ("pending", "running")

# Terminal statuses the journal's finish transaction may write
# (journal/lifecycle) and the chat sequencer accepts as a final status.
FINISH_STATUSES: tuple[RunStatus, ...] = ("completed", "failed", "cancelled")

# Statuses of a run that has stopped, including runs paused for the user;
# used by ownership, control, event subscriptions, the chat worker,
# task_monitor (ended runs) and personal_agent session tools.
TERMINAL_STATUSES: tuple[RunStatus, ...] = (*FINISH_STATUSES, "needs_attention")

# Run journal phases recovery may resume before the model is called
# (journal/recovery).
RECOVERABLE_PRE_MODEL_PHASES = ("accepted", "claimed", "pre_model")

# Run journal phases recovery may resume after a replay-safe tool step
# (journal/recovery).
RECOVERABLE_TOOL_PHASES = (
    "tool_intent_replay_safe",
    "tool_result_committed",
)

# ChatRun.kind values (persisted in request_payload["kind"]).
_KIND_PLAN_EXECUTE = "plan_execute"
KIND_PLAN_GENERATE = "plan_generate"
KIND_AUTONOMOUS_LOOP = "autonomous_loop"
KIND_PERSONAL_AGENT_TASK = "personal_agent_task"
KIND_AUTOMATION_PLAN = "automation_plan"
KIND_AUTOMATION_PROMPT = "automation_prompt"
KIND_BATCH_ITEM = "batch_item"
KIND_INTERNAL_JOB_AGENT = "internal_job_agent"
KIND_LEGACY_CHAT_STREAM = "legacy_chat_stream"

KIND_PERSONAL_AGENT_TURN = "personal_agent_turn"


class RunKind(_typing.NamedTuple):
    """How the run owners treat a run of one kind. Chat turns have no kind of their own."""

    # Who settles a run whose worker is gone. "recovery": the journal's recovery stops it
    # for attention. "watchdog": the stale-run reaper fails it and its owner starts over.
    orphan: _typing.Literal["recovery", "watchdog"]
    # Bookkeeping run hidden from chat surfaces.
    background: bool = False
    # Polls for cancellation itself; its worker must not be cancelled from outside.
    cooperative: bool = False
    # Run of a plan or loop page, whose rows from before recovery snapshots existed
    # are not chat turns either.
    workflow: bool = False


# Every kind that is not a chat turn. A new kind is added here and nowhere else.
_RUN_KINDS: dict[str, RunKind] = {
    _KIND_PLAN_EXECUTE: RunKind("watchdog", cooperative=True, workflow=True),
    KIND_PLAN_GENERATE: RunKind("recovery", workflow=True),
    KIND_AUTONOMOUS_LOOP: RunKind("watchdog", cooperative=True, workflow=True),
    KIND_PERSONAL_AGENT_TASK: RunKind("recovery"),
    KIND_PERSONAL_AGENT_TURN: RunKind("watchdog"),
    KIND_AUTOMATION_PLAN: RunKind("recovery", background=True),
    KIND_AUTOMATION_PROMPT: RunKind("recovery", background=True),
    KIND_BATCH_ITEM: RunKind("recovery"),
    KIND_INTERNAL_JOB_AGENT: RunKind("recovery", background=True),
    KIND_LEGACY_CHAT_STREAM: RunKind("recovery", background=True),
}


def _kinds(matches: _typing.Callable[[RunKind], bool]) -> tuple[str, ...]:
    return tuple(kind for kind, traits in _RUN_KINDS.items() if matches(traits))


# runs/control and runs/watchdog: never cancel these workers from outside.
COOPERATIVE_KINDS = _kinds(lambda kind: kind.cooperative)

# runs/journal/recovery: legacy rows of these kinds are left to their owners.
WORKFLOW_KINDS = _kinds(lambda kind: kind.workflow)

# runs/journal/recovery: stopped for attention when orphaned.
SAFE_STOP_ORPHAN_KINDS = _kinds(lambda kind: kind.orphan == "recovery")

# runs/watchdog: failed as soon as their worker is lost.
WATCHDOG_KINDS = _kinds(lambda kind: kind.orphan == "watchdog")

# runs/control live lists, chat sidebar_status and evaluation, personal_agent proactive_probe.
BACKGROUND_RUN_KINDS = _kinds(lambda kind: kind.background)

# Event type that closes a run's event stream; written by runs/events/writer
# and the run owners, read by chat projections and orchestration run loops.
TERMINAL_TYPE = "__terminal__"

# Event-log cursor meaning "from the very beginning of the log"
# (runs/events/store, runs/events/subscription, chat projection,
# personal_agent conversation/live).
EVENT_CURSOR_START = ""

# Recovery policies a tool may register (tool_effects/registry,
# tool_effects/intent_transactions).
RECOVERY_POLICIES = ("replay_safe", "reconcile", "never_replay")

# Why a never-replay tool call without a result is settled as unknown, by the worker that
# resumes it (tool_effects/intent_transactions) and by the sweep (tool_effects/recovery).
NEVER_REPLAY_REASON = "non-replayable tool intent has no committed result"

# Tools whose mutation commits a receipt under the effect id, which reconciliation reads
# (tool_effects/registry, tool_effects/adapters).
SCHEDULED_TASK_TOOLS = (
    "create_scheduled_task",
    "update_scheduled_task",
    "delete_scheduled_task",
)

# ── 限制与超时 ───────────────────────────────────────────────────────────

# Block time of one event-stream read in a follower (runs/events/subscription).
XREAD_BLOCK_MS = 5000

# SSE heartbeat interval of the run transport (api/transports/run_sse).
HEARTBEAT_INTERVAL_SEC = 15.0

# Time the chat worker waits for the model's first response (chat/worker/lifecycle).
FIRST_RESPONSE_TIMEOUT_SEC = 600.0

# Inactivity limit of a chat run (chat/worker/lifecycle); default of STALE_QUIET_SEC.
INACTIVITY_TIMEOUT_SEC = float(os.getenv("CHAT_RUN_INACTIVITY_TIMEOUT_SEC", "600"))

# Age after which the stale reaper inspects a run (runs/watchdog).
STALE_RUN_MAX_AGE_SEC = float(os.getenv("CHAT_RUN_MAX_AGE_SEC", "1800"))

# Interval of the stale-run reaper (orchestration/workers/run_recovery).
STALE_REAPER_INTERVAL_SEC = float(os.getenv("CHAT_RUN_REAPER_INTERVAL_SEC", "300"))

# Event-stream silence that marks a run stale (runs/watchdog).
STALE_QUIET_SEC = float(os.getenv("CHAT_RUN_STALE_QUIET_SEC", str(INACTIVITY_TIMEOUT_SEC)))

# Age after which the reaper stops a run regardless of activity (runs/watchdog).
HARD_MAX_AGE_SEC = float(os.getenv("CHAT_RUN_HARD_MAX_AGE_SEC", "21600"))

# Writer lease of a run owner (runs/ownership, chat/worker, orchestration run loops).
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
# event writer (chat/worker/lifecycle, runs/events/writer).
CANCEL_VISIBILITY_SEC = 0.25

# Upper bound of the "recent runs" window (runs/control).
MAX_RECENT_RUN_SECONDS = 86400
