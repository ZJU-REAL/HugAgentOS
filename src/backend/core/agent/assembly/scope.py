"""What every stage of one agent assembly reads and none of them changes."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from core.agent.api_access.scope import AgentApiExecutionScope
from core.agent.assembly.capability_selection import RequiredCapabilities
from core.workspace.sandbox.permissions.authority import ApprovalAuthority

logger = logging.getLogger("core.agent.assembly")


@dataclass(frozen=True)
class AssemblyScope:
    """Who the agent acts for, where it may reach, and what to tell the user about it."""

    #: Set for a request made with an agent's API key.
    api: Optional[AgentApiExecutionScope] = None
    #: Set for a benchmark attempt.
    evaluation: Any = None
    authority: ApprovalAuthority = ApprovalAuthority.ACCOUNT
    #: Keys the capabilities a desktop run freezes; the run id, or one of its own without it.
    capability_run_key: Optional[str] = None
    #: The provider an administrator set for every sub-agent, when this is one.
    shared_subagent_model: Any = None
    required: RequiredCapabilities = field(default_factory=RequiredCapabilities)
    #: Capabilities that turned out unavailable; the prompt passes them on to the user.
    notices: list[str] = field(default_factory=list)
    started_ns: int = field(default_factory=time.perf_counter_ns)

    @property
    def for_account(self) -> bool:
        """An ordinary run of the account: neither an API key's nor a benchmark's."""
        return self.api is None and self.evaluation is None

    def notice(self, message: str) -> None:
        if message not in self.notices:
            self.notices.append(message)

    def log_step(self, message: str, *args: Any) -> None:
        """Log an assembly step with the time since the assembly began."""
        elapsed_ms = (time.perf_counter_ns() - self.started_ns) / 1_000_000
        logger.info("[factory] +%.3fms " + message, elapsed_ms, *args)
