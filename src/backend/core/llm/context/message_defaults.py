"""Default provenance for each message role and block type, and how explicit values override it."""
from __future__ import annotations
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from core.llm.constants import (
    KIND_ASSISTANT,
    KIND_ATTACHMENT,
    KIND_SYSTEM_RULE,
    KIND_THINKING,
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
    KIND_USER_INPUT,
    POLICY_DROP,
    POLICY_HEAD_TAIL,
    POLICY_NEVER,
    VISIBILITY_MODEL,
)

# AgentScope 2.0: tool_call / tool_result blocks may **only** be attached to
# assistant messages (user allows only text/data, system only text), so the
# "tool" carrier rows of history replay render as assistant messages. The dict
# layer keeps the "tool" marker so compaction can tell a result carrier from a
# step boundary — see core/llm/runtime/model_steps.py.
_ROLE_ALIASES = MappingProxyType({"human": "user", "ai": "assistant", "tool": "assistant"})
_MESSAGE_ROLES = frozenset({"user", "assistant", "system"})


def alias_role(raw_role: str) -> str:
    """The AgentScope role a persisted row's role name stands for."""
    return _ROLE_ALIASES.get(raw_role, raw_role)


def message_role(raw_role: str) -> str:
    """The AgentScope message role a persisted row renders as; unknown roles are user."""
    role = alias_role(raw_role)
    return role if role in _MESSAGE_ROLES else "user"


def content_blocks(content: Any) -> list[Any]:
    """A persisted row's ``content`` as a block list."""
    if isinstance(content, list):
        return content
    return [{"type": "text", "text": content}] if content else []


def _policy(
    kind: str, origin: str, trust: str, *,
    priority: int, token_budget: int, truncation_policy: str, render_role: str,
) -> Mapping[str, Any]:
    return MappingProxyType(dict(
        kind=kind, origin=origin, trust=trust, priority=priority, token_budget=token_budget,
        truncation_policy=truncation_policy, render_role=render_role,
    ))


_THINKING = _policy(
    KIND_THINKING, "assistant:reasoning", "assistant",
    priority=400, token_budget=0, truncation_policy=POLICY_NEVER, render_role="assistant",
)
_TOOL_CALL = _policy(
    KIND_TOOL_CALL, "agent:tool_call", "assistant",
    priority=700, token_budget=0, truncation_policy=POLICY_NEVER, render_role="assistant",
)
_TOOL_RESULT = _policy(
    KIND_TOOL_RESULT, "tool:result", "tool",
    priority=700, token_budget=20_000, truncation_policy=POLICY_HEAD_TAIL, render_role="assistant",
)
_DATA = _policy(
    KIND_ATTACHMENT, "user:attachment", "user",
    priority=650, token_budget=4_000, truncation_policy=POLICY_DROP, render_role="user",
)
_SYSTEM = _policy(
    KIND_SYSTEM_RULE, "platform:system_prompt", "platform",
    priority=1_000, token_budget=100_000, truncation_policy=POLICY_NEVER, render_role="system",
)
_ASSISTANT = _policy(
    KIND_ASSISTANT, "assistant:history", "assistant",
    priority=400, token_budget=0, truncation_policy=POLICY_NEVER, render_role="assistant",
)
_USER = _policy(
    KIND_USER_INPUT, "user:chat", "user",
    priority=500, token_budget=100_000, truncation_policy=POLICY_HEAD_TAIL, render_role="user",
)


def defaults(role: str, block_type: str) -> Mapping[str, Any]:
    """The shared, read-only provenance defaults of one block."""
    if block_type == "thinking":
        # Reasoning is handed back to the model verbatim. It is counted on its
        # own so the usage panel can show what it costs, but it is never
        # shortened or dropped apart from the step that produced it.
        return _THINKING
    if block_type == "tool_call":
        return _TOOL_CALL
    if block_type == "tool_result":
        return _TOOL_RESULT
    if block_type == "data":
        return _DATA
    if role == "system":
        return _SYSTEM
    if role == "assistant":
        return _ASSISTANT
    return _USER


def _explicit_or(explicit: Mapping[str, Any], key: str, default: Any) -> Any:
    value = explicit.get(key)
    return value if value is not None else default


def resolve_provenance(
    explicit: Mapping[str, Any], base: Mapping[str, Any], block_type: str, *, default_seq: int
) -> dict[str, Any]:
    """One block's policy and position: explicit values over the block's defaults.

    ``explicit`` is the block's recorded provenance (possibly empty), ``base``
    its defaults and ``default_seq`` its position when none was recorded. Data
    blocks are always droppable.
    """
    return {
        "kind": str(explicit.get("kind") or base["kind"]),
        "origin": str(explicit.get("origin") or base["origin"]),
        "trust": str(explicit.get("trust") or base["trust"]),
        "visibility": str(explicit.get("visibility") or VISIBILITY_MODEL),
        "priority": int(_explicit_or(explicit, "priority", base["priority"])),
        "token_budget": max(0, int(_explicit_or(explicit, "token_budget", base["token_budget"]))),
        "truncation_policy": (
            POLICY_DROP
            if block_type == "data"
            else str(explicit.get("truncation_policy") or base["truncation_policy"])
        ),
        "cache_class": str(explicit.get("cache_class") or "dynamic"),
        "created_seq": int(_explicit_or(explicit, "created_seq", default_seq)),
        "render_role": str(explicit.get("render_role") or base["render_role"]),
    }
