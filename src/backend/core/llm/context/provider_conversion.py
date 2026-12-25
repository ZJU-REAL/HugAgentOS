"""Carry context provenance through provider-formatted messages."""
from __future__ import annotations
from core.models.constants import PROVIDER_CONTEXT_META_KEY
from typing import Any, Iterable, Mapping, Sequence
from core.infra.immutable import thaw_json
from core.harness.execution_manifest import stable_hash
from core.llm.context.items import ContextItem
from core.llm.context.content import estimate_context_tokens
from core.llm.constants import (
    CONTEXT_SEQUENCE_STRIDE,
    KIND_ASSISTANT,
    KIND_SYSTEM_RULE,
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
    KIND_USER_INPUT,
    POLICY_NEVER,
    VISIBILITY_MODEL,
)

def result_pair_id(
    raw_id: str, pending: dict[str, list[str]], orphans: dict[str, int]
) -> str:
    """The oldest open call with this id that a tool result answers, or a unique orphan id."""
    if waiting := pending.get(raw_id):
        return waiting.pop(0)
    orphans[raw_id] = orphans.get(raw_id, 0) + 1
    return f"{raw_id}#orphan-result-{orphans[raw_id]}"


def items_from_provider_messages(
    messages: Sequence[Mapping[str, Any]],
) -> list[ContextItem]:
    """Reify an already-formatted provider retry as exact canonical items.

    A provider may reject media after the normal AgentScope request has
    already been assembled.  The retry is therefore a new execution
    surface.  Each complete wire message is kept atomically so its hash
    covers role, name, tool identifiers and content together; transient
    provenance metadata is removed before hashing and before transport.
    """
    items: list[ContextItem] = []
    pending_tool_pairs: dict[str, list[str]] = {}
    orphan_results: dict[str, int] = {}
    for index, raw_message in enumerate(messages):
        message = dict(raw_message)
        explicit = message.pop(PROVIDER_CONTEXT_META_KEY, None)
        explicit = explicit if isinstance(explicit, Mapping) else {}
        role = str(message.get("role") or "user")
        name = str(message.get("name") or role)
        tool_calls = message.get("tool_calls")
        if role == "assistant" and isinstance(tool_calls, list) and tool_calls:
            pair_id = f"provider-tool-batch:{index}"
            message_hash = stable_hash(message)
            message_tokens = estimate_context_tokens(message)
            for call_index, call in enumerate(tool_calls):
                call = call if isinstance(call, Mapping) else {}
                raw_pair_id = str(call.get("id") or "")
                pending_tool_pairs.setdefault(raw_pair_id, []).append(pair_id)
                items.append(
                    ContextItem.create(
                        item_id=f"provider-retry:{index}:tool-call:{call_index}",
                        kind=str(explicit.get("kind") or KIND_TOOL_CALL),
                        origin=str(explicit.get("origin") or "assistant:provider_tool_call"),
                        trust=str(explicit.get("trust") or "assistant"),
                        visibility=VISIBILITY_MODEL,
                        priority=int(explicit.get("priority") or 900),
                        token_budget=message_tokens if call_index == 0 else 0,
                        truncation_policy=POLICY_NEVER,
                        content=message if call_index == 0 else None,
                        content_ref=f"provider-message:{index}",
                        content_hash=message_hash,
                        token_estimate=message_tokens if call_index == 0 else 0,
                        cache_class="dynamic",
                        created_seq=index * CONTEXT_SEQUENCE_STRIDE + call_index,
                        render_role=role,
                        render_name=name,
                        pair_id=pair_id,
                        message_group=f"provider-retry:{index}",
                        unit_id=pair_id,
                    )
                )
            continue
        if role == "tool":
            raw_pair_id = str(message.get("tool_call_id") or "")
            defaults = {
                "kind": KIND_TOOL_RESULT,
                "origin": "tool:provider_result",
                "trust": "tool",
                "priority": 900,
                "pair_id": result_pair_id(raw_pair_id, pending_tool_pairs, orphan_results),
            }
        elif role == "system":
            defaults = {
                "kind": KIND_SYSTEM_RULE,
                "origin": "platform:provider_request",
                "trust": "platform",
                "priority": 1_000,
            }
        elif role == "assistant":
            defaults = {
                "kind": KIND_ASSISTANT,
                "origin": "assistant:provider_history",
                "trust": "assistant",
                "priority": 600,
            }
        else:
            defaults = {
                "kind": KIND_USER_INPUT,
                "origin": "user:provider_request",
                "trust": "user",
                "priority": 900,
            }
        items.append(
            ContextItem.create(
                item_id=str(explicit.get("item_id") or f"provider-retry:{index}"),
                kind=str(explicit.get("kind") or defaults["kind"]),
                origin=str(explicit.get("origin") or defaults["origin"]),
                trust=str(explicit.get("trust") or defaults["trust"]),
                visibility=VISIBILITY_MODEL,
                priority=int(explicit.get("priority") or defaults["priority"]),
                # These rows have already survived the canonical budget
                # pass.  Media recovery only removes data or replaces it
                # with a smaller textual description, so the retry must
                # preserve every resulting row exactly.
                token_budget=max(1, estimate_context_tokens(message)),
                truncation_policy=POLICY_NEVER,
                content=message,
                cache_class="dynamic",
                created_seq=int(
                    explicit.get("created_seq")
                    if explicit.get("created_seq") is not None
                    else index * CONTEXT_SEQUENCE_STRIDE
                ),
                render_role=role,
                render_name=name,
                pair_id=str(defaults.get("pair_id") or ""),
                message_group=f"provider-retry:{index}",
                unit_id=str(defaults.get("pair_id") or f"provider-retry:{index}"),
            )
        )
    return items


def provider_messages_from_items(items: Iterable[ContextItem]) -> list[dict[str, Any]]:
    """Render exact provider rows while stripping harness-only metadata."""
    rendered: list[dict[str, Any]] = []
    by_group: dict[str, dict[str, Any]] = {}
    deferred_groups: set[str] = set()
    for item in items:
        if item.visibility != VISIBILITY_MODEL:
            continue
        value = thaw_json(item.content)
        if value is None:
            deferred_groups.add(item.message_group)
            continue
        if not isinstance(value, Mapping):
            raise ValueError("provider retry context item must contain one message mapping")
        row = dict(value)
        row.pop(PROVIDER_CONTEXT_META_KEY, None)
        previous = by_group.get(item.message_group)
        if previous is not None:
            if previous != row:
                raise ValueError("provider retry group contains conflicting wire messages")
            continue
        by_group[item.message_group] = row
        rendered.append(row)
    missing = deferred_groups - set(by_group)
    if missing:
        raise ValueError(f"provider retry groups lack a wire row: {sorted(missing)}")
    return rendered
