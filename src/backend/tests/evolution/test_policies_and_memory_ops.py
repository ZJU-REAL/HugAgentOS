"""The orchestration profile: safe defaults, validation, scope; and which memory ops need a human."""

import pytest

from core.evolution.constants import ACTION_RETRY
from core.evolution.generators.memory_ops import MemoryOp, partition_by_approval
from core.evolution.profiles import profile_selection
from core.evolution.profiles.agent_profile import (
    UNBOUNDED_REACT_TURNS,
    AgentProfile,
    InterventionRule,
    builtin_profile,
    validate_profile,
)
from core.evolution.profiles.policies import policy_from_profile
from core.memory.constants import OP_REWEIGHT


def _profile(**values):
    profile = builtin_profile()
    for name, value in values.items():
        setattr(profile, name, value)
    return profile


def test_builtin_profile_changes_nothing_until_someone_publishes():
    profile = builtin_profile()
    assert validate_profile(profile) == (True, [])
    policy = policy_from_profile(profile)
    assert (policy.max_attempts_per_requirement, policy.strategy_change_after) == (6, 2)
    # The main ReAct agent has no turn cap, and a missing key must not invent one.
    assert profile.max_react_turns == UNBOUNDED_REACT_TURNS
    assert AgentProfile.from_dict({"profile_id": "p"}).max_react_turns == UNBOUNDED_REACT_TURNS
    assert AgentProfile.from_dict(profile.to_dict()).to_dict() == profile.to_dict()


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        (
            {"intervention_rules": [InterventionRule("no_progress", 2, "exec_arbitrary_code")]},
            "未知动作",
        ),
        ({"intervention_rules": [InterventionRule("no_progress", 0, ACTION_RETRY)]}, ""),
        ({"budget_multiplier": 50.0}, "预算倍数"),
        ({"tool_allowlist": ["search_web", "shell_exec"]}, "工具授权越界"),
    ],
    ids=["unknown_action", "non_positive_threshold", "runaway_budget", "widened_tools"],
)
def test_unsafe_profiles_are_rejected(values, problem):
    ok, problems = validate_profile(_profile(**values), base_tools=["search_web", "fetch_page"])
    assert ok is False and any(problem in p for p in problems)


def test_a_profile_may_narrow_tool_authority():
    narrowed = _profile(tool_allowlist=["search_web"])
    assert validate_profile(narrowed, base_tools=["search_web", "fetch_page"])[0]


_GLOBAL = _profile(profile_id="global")
_TENANT = _profile(profile_id="acme", scope={"tenant_id": "acme"})
_USER = _profile(profile_id="mine", scope={"user_id": "u1"})
_FINANCE = _profile(profile_id="finance", task_types=["finance"])


@pytest.mark.parametrize(
    ("profiles", "subject", "chosen"),
    [
        pytest.param([_GLOBAL, _TENANT], {"tenant_id": "acme"}, "acme", id="tenant_over_global"),
        pytest.param([_TENANT], {"tenant_id": "other"}, None, id="never_another_tenants"),
        pytest.param(
            [_TENANT, _USER], {"user_id": "u1", "tenant_id": "acme"}, "mine", id="user_over_tenant"
        ),
        pytest.param(
            [_GLOBAL, _FINANCE], {"task_type": "finance"}, "finance", id="specific_over_general"
        ),
        pytest.param([_FINANCE], {}, None, id="other_task_type"),
    ],
)
def test_profile_scope_resolution(profiles, subject, chosen):
    picked = profile_selection.pick_profile(profiles, **{"task_type": "chat", **subject})
    assert (picked.profile_id if picked else None) == chosen


def test_only_a_plain_reweight_may_apply_without_a_human():
    """A wrong reweight is recoverable; a deletion or a cross-user leak is not."""
    plain = MemoryOp(operation=OP_REWEIGHT)
    guarded = [
        MemoryOp(operation="delete"),
        MemoryOp(operation=OP_REWEIGHT, sensitive=True),
        MemoryOp(operation=OP_REWEIGHT, cross_user=True),
    ]
    assert partition_by_approval([plain, *guarded]) == ([plain], guarded)
