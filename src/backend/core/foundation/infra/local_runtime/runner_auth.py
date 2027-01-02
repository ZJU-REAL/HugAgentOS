"""The shared secret between the backend and its script-execution sidecar.

The sidecar executes arbitrary commands as the signed-in user. In the Docker
profile it only listens inside the compose network; in the desktop local profile
it listens on loopback, where **every process on the machine can reach it** —
including a command the agent itself just launched inside the OS sandbox. Without
a secret, that command can call ``/processes/start`` again with no confinement
attached and walk straight out of its sandbox.

So both share ``SANDBOX_RUNNER_TOKEN`` and the sidecar rejects any request without it.
The Docker profile configures it in the environment; the desktop has no shared
configuration file, so the backend mints one per launch in :func:`ensure_token` and
hands it to the sidecar it spawns. A sidecar started with no token at all is only
acceptable inside a private network, the Docker profile's boundary.
"""

from __future__ import annotations

import os
import secrets
from core.foundation.infra.constants import SANDBOX_RUNNER_TOKEN_ENV


_token = (os.getenv(SANDBOX_RUNNER_TOKEN_ENV) or "").strip()


def token() -> str:
    """The token this process uses when talking to the sidecar ("" = none)."""
    return _token


def ensure_token() -> str:
    """Return the token, minting one for this launch if none is configured.

    The spawn path puts it in the child's environment, so both ends agree without on-disk state.
    """
    global _token
    if not _token:
        _token = secrets.token_urlsafe(32)
    return _token


def auth_headers() -> dict[str, str]:
    """Authorization header for sidecar calls, empty when no token is in use."""
    return {"Authorization": f"Bearer {_token}"} if _token else {}


__all__ = ["SANDBOX_RUNNER_TOKEN_ENV", "auth_headers", "ensure_token", "token"]
