"""Shared infrastructure constants.

Owner module for ``core/foundation/infra``. Imports only the standard library.
"""

from __future__ import annotations

# ── 取值词表 ────────────────────────────────────────────────────────

# Env var carrying the local sandbox-runner token; runner_auth mints it, lifecycle exports it to child processes.
SANDBOX_RUNNER_TOKEN_ENV = "SANDBOX_RUNNER_TOKEN"
