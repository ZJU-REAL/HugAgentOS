"""Personal Agent environment settings (``PERSONAL_AGENT_*``).

Unlike ``AppSettings`` these are read each time ``personal_agent_settings()`` is called, as
the Personal Agent code read them before: the Router, the Worker and the desktop backend
are configured per process (docker/personal-agent/render-personal-agent-config.py), and
tests change them per test. Call it where a value is used; do not keep the result.
Documented in document/*/deployment/environment-variables.md and .env.example.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from .environment import _int


def _bounded(name: str, default: int, low: int) -> int:
    """An integer of at least ``low``; the default when the value is not an integer."""
    try:
        return max(low, int(os.getenv(name, str(default))))
    except ValueError:
        return default


@dataclass(frozen=True)
class PersonalAgentSettings:
    # The whole module: routes, background loops, channel routing, agent profiles.
    enabled: bool = field(default_factory=lambda: os.getenv("PERSONAL_AGENT_ENABLED", "false").strip().lower()
                          in ("1", "true", "yes", "on"))

    # Proactive checks (scheduling.heartbeat).
    heartbeat_enabled: bool = field(default_factory=lambda: os.getenv("PERSONAL_AGENT_HEARTBEAT", "on").strip().lower()
                                    not in ("off", "false", "0", "no"))
    # A backstop: no agent is admitted more often than this in one day.
    heartbeat_daily_max: int = field(default_factory=lambda: _bounded("PERSONAL_AGENT_HEARTBEAT_DAILY_MAX", 48, 1))
    # Minutes without a check and without the user before an idle check. 0 turns idle checks off;
    # scheduling.heartbeat caps it.
    proactive_idle_minutes: int = field(default_factory=lambda: _bounded("PERSONAL_AGENT_PROACTIVE_IDLE_MINUTES", 120, 0))
    proactive_idle_daily_max: int = field(default_factory=lambda: _bounded("PERSONAL_AGENT_PROACTIVE_IDLE_DAILY_MAX", 2, 0))
    # Checks one backend process admits in one sweep of the scheduler.
    proactive_admit_per_cycle: int = field(default_factory=lambda: _bounded("PERSONAL_AGENT_PROACTIVE_ADMIT_PER_CYCLE", 15, 1))
    # Checks that may wait for the Router at one time, over all agents and all backend processes.
    proactive_max_waiting: int = field(default_factory=lambda: _bounded("PERSONAL_AGENT_PROACTIVE_MAX_WAITING", 40, 1))

    # The permanent computers' own OpenSandbox controller (computer.sandbox).
    opensandbox_domain: str = field(default_factory=lambda: os.getenv("PERSONAL_AGENT_OPENSANDBOX_DOMAIN", "").strip())
    opensandbox_api_key: str = field(default_factory=lambda: os.getenv("PERSONAL_AGENT_OPENSANDBOX_API_KEY", "").strip())
    sandbox_max_total: int = field(default_factory=lambda: max(1, _int(os.getenv("PERSONAL_AGENT_SANDBOX_MAX_TOTAL", "20"), 20)))
    # Image of a permanent computer (docker/personal-agent/Dockerfile.personal-agent; also docker-compose.yml).
    image: str = field(default_factory=lambda: os.getenv("PERSONAL_AGENT_IMAGE", "hugagent-personal-agent:v5"))
    # Workspace volumes: the host path the controller mounts, and the same place as this
    # backend sees it. local_volume_root is None when unset (computer.sandbox falls back to
    # volume_root; workspace.files also when it is empty).
    volume_root: str = field(default_factory=lambda: os.getenv("PERSONAL_AGENT_VOLUME_ROOT", "").strip())
    local_volume_root: str | None = field(default_factory=lambda: os.getenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT"))

    # The hugagent CLI inside a computer (worker.tools): the server it calls, and whether
    # plain HTTP is allowed (parsed by hugagent_cli.transport.enabled).
    cli_server: str = field(default_factory=lambda: os.getenv("PERSONAL_AGENT_CLI_SERVER", "http://backend:3001"))
    cli_allow_http: str = field(default_factory=lambda: os.getenv("PERSONAL_AGENT_CLI_ALLOW_HTTP", "1"))


def personal_agent_settings() -> PersonalAgentSettings:
    """The current Personal Agent settings, read from the environment now."""
    return PersonalAgentSettings()
