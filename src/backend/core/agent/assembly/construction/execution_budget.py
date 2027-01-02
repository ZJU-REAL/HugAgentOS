"""Assembly stage: how long the run may take and how much context it may fill."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any

from agentscope.agent import ContextConfig
from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.prompts import policy
from core.agent.assembly.prompts.draft import PromptDraft
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope, logger
from core.agent.context.compaction import SUMMARIZATION_PROMPT
from core.evolution.profiles.agent_profile import AgentProfile
from core.foundation.config.settings import env_int, env_value, settings
from core.foundation.config.store.execution_options import turbo_max_iters
from core.foundation.db.constants import DEFAULT_AGENT_MAX_ITERS
from core.foundation.harness import registry
from core.foundation.harness.registry.core_services import (
    resolve_token_limit,
    resolve_trigger_ratio,
)
from core.models.constants import AUTO_COMPACT_MAX_RATIO

# **The main agent has no turn cap.** A fixed round ceiling bounds the wrong
# axis: what a long task actually exhausts is context, not rounds, and any
# number picked here is simultaneously too low for report-scale work and too
# high to catch a genuine runaway. Neither of the two things a cap was
# supposed to buy needs it:
#   - runaway protection lives in the chat-run watchdog, which can see
#     wall-clock and output (CHAT_RUN_INACTIVITY_TIMEOUT_SEC /
#     CHAT_RUN_MAX_AGE_SEC / CHAT_RUN_HARD_MAX_AGE_SEC reap silent and
#     immortal runs regardless of how many rounds they took);
#   - context exhaustion is handled by compaction.
# This is a loop backstop, not a budget — AgentScope's ReActConfig needs an
# int, and this one sits far above any real turn.
#
# Bounded budgets survive only where the bound is a deliberate contract:
# sub-agents (a delegated task that must come back), turbo's quick-lookup
# cap, a custom agent's own ``max_iters``, a published profile's turn
# budget, and the CHAT_MAIN_MAX_ITERS opt-in for operators who do want the
# main agent fenced.
_UNBOUNDED_ITERS = 100_000


@dataclass(frozen=True)
class ExecutionBudget:
    agent_name: str
    max_iters: int
    #: Share of the window that triggers compaction.
    trigger_ratio: float
    context_config: ContextConfig


def _agent_name(request: AgentRequest) -> str:
    if request.max_iters is not None or request.user_agent is None:
        return "hugagent_agent"
    kind = "subagent" if request.isolated else "agent"
    return f"{kind}_{request.user_agent.agent_id}"


def _base_iters(request: AgentRequest, profile: AgentProfile) -> int:
    if request.max_iters is not None:
        return request.max_iters
    if request.user_agent is not None:
        default = DEFAULT_AGENT_MAX_ITERS if request.isolated else _UNBOUNDED_ITERS
        return request.user_agent.max_iters or default
    if request.isolated and not request.derived_main:
        return DEFAULT_AGENT_MAX_ITERS
    # Both main-agent caps are opt-in and absent by default: the built-in
    # profile carries 0 ("no cap"), so profile resolution only bounds the
    # loop when someone publishes a profile that deliberately sets a turn
    # budget. The env override still wins over it — the profile validation
    # range tops out at 80 turns, far below what e.g. a multi-hour
    # report-generation run needs (container restart required to change,
    # like all env config).
    operator_cap = env_int(env_value("CHAT_MAIN_MAX_ITERS"), 0)
    if operator_cap > 0:
        return max(3, operator_cap)
    return profile.max_react_turns or _UNBOUNDED_ITERS


def _max_iters(request: AgentRequest, selection: CapabilitySelection) -> int:
    # Such an agent owns long-lived work. Neither main-chat operator settings
    # nor published chat profiles may impose a turn budget on its execution.
    # AgentScope requires an integer; use the platform loop sentinel rather
    # than a product-level allowance, and omit budget prompts for these runs.
    if request.profile and registry.agent_profile(request.profile).unbounded_turns:
        return sys.maxsize
    limit = _base_iters(request, selection.profile)
    if request.turbo_mode:
        # Hard cap for the quick-lookup contract: 1-2 retrieval rounds (each may
        # fan out parallel calls) plus the final answer. Admin-tunable via
        # 系统配置「极速模式」turbo.max_iters; wins over profile/env.
        if mode_limit := getattr(request.mode_spec, "max_iters", None):
            return min(limit, int(mode_limit))
        # 开了代码执行位且模式没配上限 → 不套极速的检索档硬顶（默认 4 轮
        # 会把跑代码的任务掐死），按 profile/env 的常规上限走。
        if not selection.mode.code_exec:
            return min(limit, turbo_max_iters())
    return limit


def execution_budget(
    request: AgentRequest,
    scope: AssemblyScope,
    selection: CapabilitySelection,
    draft: PromptDraft,
    model: Any,
) -> ExecutionBudget:
    """Settle the budgets and state the ones the agent has to plan with in its prompt.

    Reads the profile, the mode and the model's window. Appends the turn budget and the
    scope's notices to ``draft``, which is final after this stage.
    """
    window = int(getattr(model, "context_size", 0) or 0)
    # Resolve the shared ratio once instead of reading config at each ReAct step.
    trigger_ratio = resolve_trigger_ratio()
    logger.info(
        "[factory] compaction: model=%s, context_size=%d, trigger_threshold=%s (ratio=%s)",
        getattr(model, "model", None) or "(unknown)",
        window,
        resolve_token_limit(window, ratio=trigger_ratio),
        trigger_ratio,
    )
    # ContextConfig handles tool-result offloading and the AgentScope fallback.
    # AgentScope rejects a ratio of 0.9 or above — its own constraint, unrelated
    # to our compaction policy, so it is expressed against that policy's ceiling
    # rather than restated as a literal.
    context_config = ContextConfig(
        trigger_ratio=min(trigger_ratio, AUTO_COMPACT_MAX_RATIO - 0.01),
        # 单条工具结果进上下文的上限（完整文本 offloader 落盘到会话工作目录 .offload，
        # 模型按需读回）。保持 20k 不再收紧：批量场景已由 run_job 接走（逐项结果根本
        # 不进主上下文），主对话这边继续保留完整的单条可读性更划算。需要时用
        # CHAT_TOOL_RESULT_LIMIT 按部署调。
        tool_result_limit=int(request.tool_result_limit or settings.compaction.tool_result_limit),
        compression_prompt=SUMMARIZATION_PROMPT,
    )
    # AgentScope's native long_term_memory is not mounted: it awaits vector retrieval
    # before every reply and extraction before the reply ends, delaying the first SSE
    # frame and the meta event. Retrieval runs under a time budget in
    # ``core.agent.turn.memory.retrieval``; saving runs after the stream closes.
    if request.memory_enabled and request.current_user_id:
        scope.log_step("memory=on (manual non-blocking pipeline)")

    profile, max_iters = selection.profile, _max_iters(request, selection)
    # Budget spending policy, injected only where a budget exists; skipped
    # without tools, where "spend your rounds on parallel calls" has
    # nothing to describe.
    if max_iters < _UNBOUNDED_ITERS and not request.disable_tools:
        draft.append(
            "runtime/turn_budget",
            policy.render_turn_budget_hint(max_iters),
            sep="",
            origin="orchestration:profile",
            trust="governed_runtime",
            priority=990,
            cache_class="run_policy",
            budget=int(max_iters),
            version=str(profile.version),
            reference=f"profile:{profile.profile_id}",
        )
    if scope.notices:
        draft.append(
            "runtime/capability_availability",
            policy.render_capability_notices(scope.notices),
            sep="",
            origin="capability:availability",
            trust="governed_runtime",
            priority=991,
            cache_class="run_policy",
        )
    return ExecutionBudget(_agent_name(request), max_iters, trigger_ratio, context_config)
