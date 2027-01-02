"""Which sub-agents the main agent sees this turn, and the one the user asks for."""

from __future__ import annotations

import logging

import core.agent.turn.preparation.targets as targets
from core.agent.context.items import text_context_row
from core.agent.subagents.prompts import (
    build_explicit_subagent_command_hint,
    build_subagent_mention_hint,
)
from core.agent.turn.state import MainTurn
from core.capabilities.agents import builtin, edition
from core.foundation.auth.accounts import users
from core.foundation.db.threads import run_in_session
from core.foundation.harness.constants import KIND_REMINDER, POLICY_NEVER

logger = logging.getLogger(__name__)


def _read_directory(db, user_id: str, *, evaluation: bool) -> tuple[list, set]:
    own = [] if evaluation else edition.UserAgentService(db).list_for_user(user_id)
    return own, users.UserService(db).get_disabled_builtin_subagent_ids(user_id)


async def load_directory(turn: MainTurn) -> tuple[list, set]:
    """The user's own sub-agents and the ids of the built-in ones they switched off."""
    context = turn.context
    try:
        return await run_in_session(
            _read_directory,
            str(context.get("user_id", "")),
            evaluation=bool(context.get("evaluation_session")),
        )
    except Exception as exc:
        logger.warning("[workflow] failed to load visible subagents: %s", exc)
        return [], set()


def accessible(user_agents, parent_runtime, disabled_builtin_ids, summoned_ids) -> list:
    """The default agent directory plus any agent summoned this turn.

    Disabled agents stay out of the main agent's initial context. An explicit
    ``@``/command may add exactly the selected accessible agent for this turn;
    the route layer has already enforced ownership and platform visibility.
    """
    summoned = {str(agent_id) for agent_id in summoned_ids if agent_id}
    everything = builtin.merge_builtin_subagents(
        user_agents, parent_runtime, disabled_agent_ids=disabled_builtin_ids, include_disabled=True
    )
    return [
        item
        for item in everything
        if item.get("is_enabled", True) or str(item.get("agent_id") or "") in summoned
    ]


def select(turn: MainTurn, user_agents: list, disabled_builtin_ids: set) -> None:
    """Fill the turn's available and mentioned sub-agents and the one it is delegated to."""
    context = turn.context
    command = context.get("explicit_subagent_command")
    commanded = str((command.get("agent_id") if isinstance(command, dict) else "") or "")
    mentioned = str(context.get("mention_agent_id") or "")
    turn.available_subagents = accessible(
        user_agents,
        targets.enabled_capability_ids(context),
        disabled_builtin_ids,
        [commanded, mentioned],
    )
    # Prefer the structured per-turn target. Text parsing remains a
    # compatibility fallback for callers that only include @name.
    turn.delegated_to = delegated = commanded or mentioned
    if delegated and any(
        str(item.get("agent_id") or "") == delegated for item in turn.available_subagents
    ):
        turn.mentioned_ids = [delegated]
    else:
        turn.mentioned_ids = parse_agent_mentions(turn.user_message, turn.available_subagents)


def of_mode(spec, available, mentioned_ids) -> list:
    """收窄模式下最终可见的子智能体 = 模式圈定的那批 ∪ 本轮被显式 @ 的那个。

    模式没圈任何子智能体时，只有本轮被呼唤的那个能入场（极速模式一直是这么做的）。
    圈了就以模式名单为准，再并上本轮呼唤的，免得用户 @ 了一个模式里没列的智能体时
    那次呼唤被无声吞掉。
    """
    keep = {a for a in (getattr(spec, "agent_ids", ()) or ()) if isinstance(a, str) and a.strip()}
    keep |= {str(m) for m in mentioned_ids if m}
    return [item for item in available if str((item or {}).get("agent_id") or "") in keep]


def parse_agent_mentions(message: str, available_agents: list) -> list:
    """Parse @agent_name mentions from user message.

    Returns matched ``agent_id``s in message order. Names may share a prefix
    (``搜索`` vs ``搜索助手``): candidates are tried longest first and matched
    ranges are reserved, so ``@搜索助手`` does not also mention ``搜索``.
    """
    candidates = [a for a in available_agents or [] if a.get("name")]
    candidates.sort(key=lambda a: len(a["name"]), reverse=True)

    consumed: list = []  # non-overlapping (start, end) char ranges

    # (position, agent_id) — sorted at the end to preserve message order
    hits: list = []
    for agent in candidates:
        token = "@" + agent["name"]
        start = 0
        while True:
            idx = message.find(token, start)
            if idx < 0:
                break
            end = idx + len(token)
            if not any(idx < e and end > s for s, e in consumed):
                consumed.append((idx, end))
                hits.append((idx, agent["agent_id"]))
            start = end

    hits.sort(key=lambda x: x[0])
    return list(dict.fromkeys(aid for _, aid in hits))


def add_delegation_hint(turn: MainTurn) -> None:
    """Put the per-turn sub-agent constraint next to the current user message.

    It stays out of the system prompt so the LLM provider's prefix cache hits
    across turns within a chat (otherwise every turn with different targets
    would re-build the cache from scratch). A strict natural-language command
    remains on this normal model stream; it only constrains the model's next
    real tool call instead of fabricating one in the workflow layer.
    """
    if not (turn.mentioned_ids and turn.visible_subagents):
        return
    if turn.delegated_to:
        hint = build_explicit_subagent_command_hint(turn.visible_subagents, turn.delegated_to)
    else:
        hint = build_subagent_mention_hint(turn.visible_subagents, turn.mentioned_ids)
    messages = turn.session_messages
    if hint and messages and messages[-1].get("role") in ("user", "human"):
        messages.insert(
            -1,
            text_context_row(
                hint,
                item_id="harness:subagent_routing",
                kind=KIND_REMINDER,
                origin="harness:subagent_routing",
                trust="system",
                created_seq=0,
                priority=950,
                token_budget=4_000,
                truncation_policy=POLICY_NEVER,
            ),
        )
