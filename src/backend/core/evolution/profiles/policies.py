"""The autonomous loop's projection of the active agent profile.

A projection rather than a separate asset: there is no second store to publish to,
so the loop's numbers cannot disagree with the profile they came from.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.evolution.profiles.agent_profile import AgentProfile
from core.evolution.profiles.profile_selection import load_active_profile


@dataclass
class LoopPolicy:
    """What ``autonomous_loop`` needs from the active profile."""

    version: str = "builtin"
    max_attempts_per_requirement: int = 6
    strategy_change_after: int = 2
    budget_multiplier: float = 1.0


def policy_from_profile(profile: AgentProfile) -> LoopPolicy:
    """Project a profile onto the loop's knobs."""
    return LoopPolicy(
        version=profile.version,
        max_attempts_per_requirement=profile.loop_max_attempts_per_requirement,
        strategy_change_after=profile.loop_strategy_change_after,
        budget_multiplier=profile.budget_multiplier,
    )


def load_loop_policy(*, tenant_id: str, user_id: str = "") -> LoopPolicy:
    """The loop's policy for **this run**.

    Resolved per run, so publishing needs no restart, and per tenant, so one
    tenant's tuning never reaches another.
    """
    profile = load_active_profile(
        task_type="autonomous_loop", user_id=user_id, tenant_id=tenant_id
    )
    return policy_from_profile(profile)
