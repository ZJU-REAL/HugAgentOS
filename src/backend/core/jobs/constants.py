"""Shared job-runtime constants: job status sets and timing limits.

Owner module for ``core/jobs``. Imports only the standard library. Status values
are persisted in ``jobs.status``.
"""

from __future__ import annotations

# ── 取值词表 ────────────────────────────────────────────────────────

# Job statuses still in flight (state, runtime, api/routes/v1/jobs).
LIVE = ("pending", "running")
# Job statuses after which nothing runs (state, runtime, supervisor).
TERMINAL = ("completed", "failed", "cancelled", "interrupted", "paused")


# ── 限制与超时 ───────────────────────────────────────────────────────

# Execution lease length a worker renews while it owns a job (state).
LEASE_SECONDS = 90
# How long a job may stay pending before the supervisor gives up on its start (supervisor, runtime).
STARTUP_SECONDS = 30.0
# Sandboxes whose probed job-callback base stays cached; least recently used drop first (callback).
CALLBACK_BASE_CACHE_MAX = 1024
