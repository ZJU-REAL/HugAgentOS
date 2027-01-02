"""Autonomous-loop support — goal decomposition + acceptance-criteria extraction.

Verdicts are not made here: script checks and the worker's own report proved unreliable
(a run with no verify command was judged 5/5 achieved although the site never changed), so
the read-only reviewer in ``orchestration/loops/reviewer.py`` opens the real output instead.
This module keeps the pre-run preparation: requirements and acceptance criteria.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.foundation.harness.registry.capability_runtime import child_scope
from core.foundation.infra.logging import get_logger
from core.foundation.infra.text.json_output import (
    parse_json_array_lenient as _parse_json_array_lenient,
)

logger = get_logger(__name__)


@dataclass
class GoalSpec:
    """The goal a loop must achieve + its acceptance criteria."""

    objective: str
    acceptance_criteria: List[str] = field(default_factory=list)


async def decompose_requirements(
    *,
    goal_spec: "GoalSpec",
    model_name: Optional[str],
    user_id: str,
    capability_scope: str = "",
) -> List[Dict[str, Any]]:
    """Split a goal into discrete, independently verifiable ``{id, description}`` requirements.

    On failure the single requirement is the goal itself; this must never drag down the loop.
    """
    prompt = (
        "你是一个自主循环的初始化器（Initializer）。把下面的目标拆成一组**离散、可独立核验**"
        "的需求，让循环之后能一次只啃一条、逐条做扎实。\n\n"
        f"目标：\n{goal_spec.objective}\n\n"
        + (
            "已知验收标准（据此拆，勿遗漏）：\n"
            + "\n".join(f"- {c}" for c in goal_spec.acceptance_criteria)
            + "\n\n"
            if goal_spec.acceptance_criteria
            else ""
        )
        + "拆解规则：拆成 3~8 条需求，每条是一个能客观判断「做没做到」的具体特性/改动"
        "（如某个功能模块、某块页面、某类数据/交互/文案）。粒度适中，别拆太碎也别一锅烩。\n\n"
        "严格只输出 JSON 数组，每个元素形如："
        '{"id":"R1","description":"..."}。不要任何多余文字。'
    )
    items: Optional[List[Any]] = None
    try:
        text = await _judge_once(
            prompt,
            model_name=model_name,
            user_id=user_id,
            capability_scope=child_scope(capability_scope, "loop-model", "decompose"),
        )
        items = _parse_json_array_lenient(text)
    except Exception as exc:  # noqa: BLE001 - decomposition must never drag down the loop
        logger.warning("[loop-eval] decompose failed: %s", exc)

    reqs: List[Dict[str, Any]] = []
    for i, raw in enumerate(items or [], start=1):
        if not isinstance(raw, dict):
            continue
        desc = str(raw.get("description", "")).strip()
        if not desc:
            continue
        reqs.append({"id": raw.get("id") or f"R{i}", "description": desc})
    # Fallback: nothing decomposed -> single requirement = the goal itself.
    if not reqs:
        reqs = [{"id": "R1", "description": goal_spec.objective}]
    return reqs


async def extract_acceptance_criteria(
    *,
    objective: str,
    model_name: Optional[str],
    user_id: str,
    capability_scope: str = "",
) -> List[str]:
    """Split the goal into 3-5 checkable acceptance criteria for the reviewer.

    On failure returns ``[]`` (the driver falls back to ``[objective]``).
    """
    prompt = (
        "把下面这个任务目标拆解成 3-5 条**可核对**的验收标准（每条是一个能客观判断"
        "满足/不满足的具体条件，避免空泛）。目标：\n"
        f"{objective}\n\n"
        '严格只输出 JSON 数组，形如 ["标准1", "标准2", "标准3"]，不要任何多余文字。'
    )
    try:
        text = await _judge_once(
            prompt,
            model_name=model_name,
            user_id=user_id,
            capability_scope=child_scope(capability_scope, "loop-model", "criteria"),
        )
        obj = _parse_json_array_lenient(text)
        if obj:
            return [str(x).strip() for x in obj if str(x).strip()][:5]
    except Exception as exc:  # noqa: BLE001
        logger.warning("[loop-eval] criteria extraction failed: %s", exc)
    return []


async def _judge_once(
    prompt: str,
    *,
    model_name: Optional[str],
    user_id: str,
    capability_scope: str = "",
    chat_mode: str = "fast",
    scope_name: str = "judge",
) -> str:
    """One-shot pure-text call: a tool-less agent with no sandbox access."""
    from core.agent.assembly import AgentRequest, create_agent_executor
    from core.agent.loop.streaming.streaming_agent import StreamingAgent
    from core.agent.mcp.cleanup import close_clients

    agent, clients = await create_agent_executor(
        AgentRequest(
            disable_tools=True,
            enabled_skill_ids=[],  # Required; otherwise the all-skills fallback lets the pure-text agent run tools
            chat_mode=chat_mode,
            model_name=model_name,
            # 与评审员/规划器同一个后台可配角色（模型管理 → 自主循环评审与规划）；
            # 未配置时回落 main_agent。
            model_role="loop_reviewer",
            current_user_id=user_id,
            capability_scope=child_scope(capability_scope, "loop-model", scope_name),
        )
    )
    sa = StreamingAgent(agent, clients)
    text = ""
    try:
        async for et, payload in sa.stream(
            [{"role": "user", "content": prompt}],
            {"user_id": user_id, "enable_thinking": False, "chat_mode": chat_mode},
        ):
            if et == "text_delta":
                text += payload
            elif et == "error":
                logger.warning("[loop-eval] %s LLM error: %s", scope_name, payload)
                break
    finally:
        await close_clients(clients)
    return text
