"""Release control: a candidate travels
``draft → replay_passed → shadow → canary → active → retired`` and can drop into
``rejected`` or ``rolled_back`` along the way.

* **Only release control moves an active pointer.** Generators propose.
* **A generator cannot approve its own proposal.**
* **Shadow output never reaches a user.**
* **Canary bucketing is stable**: a user stays in the same bucket for a release.
  Canary is also the only randomised comparison here, so the headline effect size
  comes from it; replay is a screening filter.
* **The rollback target is recorded at promotion time.**
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple

from core.evolution.constants import (
    ACTIVE,
    CANARY,
    CANARY_STEPS,
    DRAFT,
    REJECTED,
    REPLAY_PASSED,
    RETIRED,
    ROLLED_BACK,
    SHADOW,
)

# Legal transitions between the stages in ``core.evolution.constants``. Anything
# absent is refused — an illegal jump is how a candidate would reach production
# without the verification its tier demands.
TRANSITIONS: Dict[str, Tuple[str, ...]] = {
    DRAFT: (REPLAY_PASSED, REJECTED),
    REPLAY_PASSED: (SHADOW, CANARY, REJECTED),
    SHADOW: (CANARY, REJECTED, ROLLED_BACK),
    CANARY: (ACTIVE, REJECTED, ROLLED_BACK),
    ACTIVE: (RETIRED, ROLLED_BACK),
    RETIRED: (ROLLED_BACK,),
    REJECTED: (),
    ROLLED_BACK: (),
}


class ReleaseError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def is_legal_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, ())


def assert_transition(current: str, target: str) -> None:
    if not is_legal_transition(current, target):
        raise ReleaseError(
            "illegal_transition", f"不允许的状态跳转 {current} → {target}"
        )


def next_traffic(current_percent: int) -> int:
    """The next ramp step, or the current value once fully ramped."""
    for step in CANARY_STEPS:
        if step > current_percent:
            return step
    return CANARY_STEPS[-1]


def in_canary_bucket(
    *, release_id: str, subject_id: str, traffic_percent: int
) -> bool:
    """Stable hash bucketing.

    Keyed on (release, subject), so an assignment is fixed for the life of a release,
    independent across releases, and recomputable during analysis.
    """
    if traffic_percent <= 0:
        return False
    if traffic_percent >= 100:
        return True
    if not subject_id:
        return False
    digest = hashlib.sha256(f"{release_id}:{subject_id}".encode("utf-8")).hexdigest()
    return (int(digest[:8], 16) % 100) < traffic_percent


@dataclass
class GuardrailBreach:
    metric: str
    observed: float
    threshold: float
    window: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Direction each metric must not exceed: a wrong sign would roll back every healthy
# release, or never roll back a broken one.
_HIGHER_IS_WORSE = {
    "failure_rate",
    "denial_rate",
    "p95_latency_ms",
    "cost_usd",
    "safety_violations",
}
_LOWER_IS_WORSE = {"success_rate", "quality_score"}


def evaluate_guardrails(
    observed: Dict[str, float], thresholds: Dict[str, float], *, window: str = ""
) -> List[GuardrailBreach]:
    """Return every breach; an empty list means the release may continue."""
    breaches: List[GuardrailBreach] = []
    for metric, limit in (thresholds or {}).items():
        if metric not in observed:
            continue
        value = observed[metric]
        if metric in _HIGHER_IS_WORSE and value > limit:
            breaches.append(GuardrailBreach(metric, value, limit, window))
        elif metric in _LOWER_IS_WORSE and value < limit:
            breaches.append(GuardrailBreach(metric, value, limit, window))
    return breaches


def should_auto_rollback(breaches: List[GuardrailBreach]) -> bool:
    """Any breach rolls back: each guardrail is already the unacceptable level."""
    return bool(breaches)


def missing_verification(
    risk_tier: str, completed: List[str], target_stage: str
) -> List[str]:
    """What a candidate still owes before entering ``target_stage``."""
    from core.evolution.ir import required_verification

    required = list(required_verification(risk_tier))
    needed_by_stage = {
        SHADOW: ["replay"],
        CANARY: ["replay", "shadow"],
        ACTIVE: required,
    }.get(target_stage, [])
    return [item for item in needed_by_stage if item in required and item not in completed]


def can_promote(
    *,
    current_stage: str,
    target_stage: str,
    risk_tier: str,
    completed_verification: List[str],
    proposer: str,
    approver: Optional[str],
) -> Tuple[bool, str]:
    """Whether a promotion is allowed, and why not if it is not."""
    if not is_legal_transition(current_stage, target_stage):
        return False, f"illegal_transition:{current_stage}->{target_stage}"

    if target_stage == ACTIVE:
        if not approver:
            return False, "approval_required"
        if approver == proposer:
            return False, "self_approval_forbidden"

    outstanding = missing_verification(risk_tier, completed_verification, target_stage)
    if outstanding:
        return False, f"missing_verification:{','.join(outstanding)}"

    return True, ""


def new_release_id() -> str:
    return f"rel_{uuid.uuid4().hex[:20]}"
