"""Choose the context items that fit the window and record what became of every candidate."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping, Optional, Sequence

from core.agent.constants import CONTEXT_SCHEMA_VERSION, VISIBILITY_MANIFEST_ONLY, VISIBILITY_MODEL
from core.agent.context import content
from core.agent.context.items import ContextAssembly, ContextItem
from core.foundation.harness.constants import (
    CONVERSATION_KINDS,
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
    KIND_USER_INPUT,
    POLICY_HEAD_TAIL,
    POLICY_NEVER,
    POLICY_TAIL,
    STEP_KINDS,
    TOOL_KINDS,
)
from core.foundation.harness.execution_manifest import CanonicalDocument

logger = logging.getLogger(__name__)

_SHRINKABLE = frozenset({POLICY_HEAD_TAIL, POLICY_TAIL})

# Items that are kept or dropped together: one ReAct step, or a single item.
Unit = list[ContextItem]


def _tokens(item: ContextItem) -> int:
    return 0 if item.visibility == VISIBILITY_MANIFEST_ONLY else item.token_estimate


def _unit_tokens(unit: Sequence[ContextItem]) -> int:
    return sum(map(_tokens, unit))


def _mandatory(item: ContextItem) -> bool:
    if item.visibility == VISIBILITY_MANIFEST_ONLY:
        return True
    return item.kind not in STEP_KINDS and item.truncation_policy == POLICY_NEVER


def _keep_first(unit: Sequence[ContextItem]) -> tuple[Any, ...]:
    """Sort key of units outside the conversation: priority, then recency."""
    return (
        -max(i.priority for i in unit),
        -max(i.created_seq for i in unit),
        tuple(sorted(i.item_id for i in unit)),
    )


def _tool_pairs_balanced(unit: Sequence[ContextItem]) -> bool:
    """Every tool call of the unit has its result in it, and the other way round."""
    calls, results = Counter(), Counter()
    for item in unit:
        if item.kind in TOOL_KINDS:
            if not item.pair_id:
                return False
            (calls if item.kind == KIND_TOOL_CALL else results)[item.pair_id] += 1
    return calls == results


@dataclass
class _Decisions:
    """What happened to every candidate of one assembly, for the manifest."""

    candidates: Sequence[ContextItem]
    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    excluded: dict[str, ContextItem] = field(default_factory=dict)
    pruned: int = 0
    cut: int = 0

    def __post_init__(self) -> None:
        self.arrival = {item.item_id: index for index, item in enumerate(self.candidates)}

    def start(self, unit: Sequence[ContextItem]) -> int:
        """Where the unit begins in the request."""
        return min(self.arrival[item.item_id] for item in unit)

    def ordered(self, items: Iterable[ContextItem]) -> tuple[ContextItem, ...]:
        return tuple(sorted(items, key=lambda item: self.arrival[item.item_id]))

    def exclude(self, unit: Iterable[ContextItem], reason: str) -> None:
        for item in unit:
            self.records[item.item_id].update(action="excluded", reason=reason, final_tokens=0)
            self.excluded[item.item_id] = item

    def cap(self, item: ContextItem) -> Optional[ContextItem]:
        """Hold the item to its own token budget; None when nothing of it may stay."""
        original = item.token_estimate
        budget = item.token_budget + sum(
            content.estimate_context_tokens(b) for b in content.tool_result_images(item.content)
        )
        record = self.records[item.item_id] = {
            "action": "included",
            "original_tokens": original,
            "final_tokens": original,
        }
        if (
            item.visibility == VISIBILITY_MANIFEST_ONLY
            or item.truncation_policy == POLICY_NEVER
            or original <= budget
        ):
            return item
        if item.truncation_policy in _SHRINKABLE and item.token_budget > 0:
            shrunk = _shrink_to(item, budget)
            if shrunk.token_estimate <= budget:
                record.update(action="truncated", final_tokens=shrunk.token_estimate)
                return shrunk
        if item.kind == KIND_TOOL_RESULT:
            pruned = item.with_content(content.prune_tool_output(item.content, original))
            logger.warning(
                "[context] tool result %s cannot fit its %d-token budget (%d tokens); sent as a placeholder",
                item.item_id,
                budget,
                original,
            )
            record.update(action="pruned", reason="item_budget", final_tokens=pruned.token_estimate)
            return pruned
        self.exclude([item], "item_budget")
        return None


def _shrink_to(item: ContextItem, budget: int) -> ContextItem:
    target = budget
    while True:
        shrunk = item.with_content(
            content.truncate_content(item.content, target, item.truncation_policy)
        )
        if shrunk.token_estimate <= budget or target <= 1:
            return shrunk
        target = max(1, target - (shrunk.token_estimate - budget))


def _group_units(items: Sequence[ContextItem], decisions: _Decisions) -> list[Unit]:
    """Group items by unit, a tool result always with its call.

    A pair whose calls sit in different units cannot be matched and is left out.
    """
    call_units: dict[str, str] = {}
    ambiguous: set[str] = set()
    for item in items:
        if item.kind == KIND_TOOL_CALL and item.pair_id:
            if call_units.get(item.pair_id, item.unit_id) != item.unit_id:
                ambiguous.add(item.pair_id)
            call_units[item.pair_id] = item.unit_id
    units: dict[str, Unit] = {}
    for item in items:
        if item.kind in TOOL_KINDS and item.pair_id in ambiguous:
            decisions.exclude([item], "malformed_tool_pair")
            continue
        if item.kind == KIND_TOOL_RESULT:
            call_unit = call_units.get(item.pair_id, item.unit_id)
            if item.unit_id != call_unit:
                item = replace(item, unit_id=call_unit)
        units.setdefault(item.unit_id, []).append(item)
    return list(units.values())


@dataclass
class _Selection:
    """The units of one request by how they compete for the budget."""

    #: Always sent: rules, the request, and the steps taken since it.
    kept: list[Unit] = field(default_factory=list)
    protected: list[Unit] = field(default_factory=list)
    #: Reminders, memory and the like: by priority, as long as there is room.
    aside: list[Unit] = field(default_factory=list)
    #: Earlier turns: the oldest go first.
    conversation: list[Unit] = field(default_factory=list)


def _classify(units: Iterable[Unit], decisions: _Decisions) -> _Selection:
    request_index = max(
        (
            decisions.arrival[item.item_id]
            for item in decisions.candidates
            if item.kind == KIND_USER_INPUT
            and item.truncation_policy == POLICY_NEVER
            and item.visibility == VISIBILITY_MODEL
        ),
        default=None,
    )
    selection = _Selection()
    for unit in units:
        if any(map(_mandatory, unit)):
            selection.kept.append(unit)
        elif (
            request_index is not None
            and any(item.kind in STEP_KINDS for item in unit)
            and decisions.start(unit) > request_index
        ):
            selection.protected.append(unit)
        elif not _tool_pairs_balanced(unit):
            decisions.exclude(unit, "malformed_tool_pair")
        elif all(item.kind in CONVERSATION_KINDS for item in unit):
            selection.conversation.append(unit)
        else:
            selection.aside.append(unit)
    selection.aside.sort(key=_keep_first)
    selection.conversation.sort(key=decisions.start)
    return selection


def _fill_aside(units: Iterable[Unit], room: int, decisions: _Decisions) -> Unit:
    """Take the units that fit into ``room``, shortening a single item when that helps."""
    taken: Unit = []
    for unit in units:
        needed = _unit_tokens(unit)
        if needed > max(0, room):
            shrunk = _shrink_into(unit, room, decisions)
            if shrunk is None:
                decisions.exclude(unit, "budget")
                continue
            unit, needed = [shrunk], _tokens(shrunk)
        taken += unit
        room -= needed
    return taken


def _shrink_into(unit: Unit, room: int, decisions: _Decisions) -> Optional[ContextItem]:
    item = unit[0]
    if len(unit) > 1 or room <= 0 or item.truncation_policy not in _SHRINKABLE:
        return None
    shrunk = item.with_content(content.truncate_content(item.content, room, item.truncation_policy))
    if _tokens(shrunk) >= _tokens(item) or _tokens(shrunk) > room:
        return None
    decisions.records[item.item_id].update(action="truncated", final_tokens=shrunk.token_estimate)
    return shrunk


def _fit_conversation(units: list[Unit], room: int, decisions: _Decisions) -> Unit:
    """Make earlier turns fit: replace old tool output first, then drop the oldest units."""
    excess = sum(map(_unit_tokens, units)) - room
    for unit in units:
        for index, item in enumerate(unit):
            if excess <= 0:
                break
            if item.kind != KIND_TOOL_RESULT or item.truncation_policy == POLICY_NEVER:
                continue
            pruned = item.with_content(content.prune_tool_output(item.content, item.token_estimate))
            if (saved := _tokens(item) - _tokens(pruned)) <= 0:
                continue
            excess -= saved
            unit[index] = pruned
            decisions.records[item.item_id].update(
                action="pruned", final_tokens=pruned.token_estimate
            )
            decisions.pruned += 1
    while units and excess > 0:
        dropped = units.pop(0)
        excess -= _unit_tokens(dropped)
        decisions.cut += 1
        decisions.exclude(dropped, "budget_cut")
    return [item for unit in units for item in unit]


class ContextAssembler:
    """Explicit, unit-level context selection preserving arrival order and ReAct step integrity."""

    def __init__(
        self, *, total_budget: int, budget_details: Optional[Mapping[str, int]] = None
    ) -> None:
        self.total_budget = max(0, int(total_budget))
        self.budget_details = {
            str(k): max(0, int(v)) for k, v in sorted((budget_details or {}).items())
        }

    def assemble(self, items: Iterable[ContextItem]) -> ContextAssembly:
        candidates = list(items)
        counts = Counter(item.item_id for item in candidates)
        if duplicates := sorted(item_id for item_id, count in counts.items() if count > 1):
            raise ValueError(f"context item_id values must be unique: {duplicates}")

        decisions = _Decisions(candidates)
        capped = [
            item for candidate in candidates if (item := decisions.cap(candidate)) is not None
        ]
        selection = _classify(_group_units(capped, decisions), decisions)

        included = [item for unit in [*selection.kept, *selection.protected] for item in unit]
        used = _unit_tokens(included)
        over_budget = used > self.total_budget
        aside = _fill_aside(selection.aside, self.total_budget - used, decisions)
        used += _unit_tokens(aside)
        conversation = _fit_conversation(
            selection.conversation, self.total_budget - used, decisions
        )
        used += _unit_tokens(conversation)

        return self._seal(
            decisions,
            decisions.ordered([*included, *aside, *conversation]),
            {
                "schema_version": CONTEXT_SCHEMA_VERSION,
                "total_budget": self.total_budget,
                "used_tokens": used,
                "over_budget": over_budget,
                "protected_units": len(selection.protected),
                "cut_units": decisions.cut,
                "pruned_items": decisions.pruned,
            },
        )

    def _seal(
        self, decisions: _Decisions, included: tuple[ContextItem, ...], payload: dict[str, Any]
    ) -> ContextAssembly:
        """Record every candidate's fate and freeze the result."""
        final = {item.item_id: item for item in included}
        payload["included"], payload["excluded"] = [], []
        for candidate in decisions.candidates:
            item = final.get(candidate.item_id)
            entry = {
                **(item or candidate).to_manifest(),
                **decisions.records[candidate.item_id],
            }
            payload["included" if item is not None else "excluded"].append(entry)
        if self.budget_details:
            payload["budget_details"] = dict(self.budget_details)
        return ContextAssembly(
            included=included,
            excluded=decisions.ordered(decisions.excluded.values()),
            document=CanonicalDocument.of_json_data(payload),
            payload=payload,
            used_tokens=payload["used_tokens"],
            total_budget=self.total_budget,
            over_budget=payload["over_budget"],
            cut_units=payload["cut_units"],
            pruned_items=payload["pruned_items"],
            budget_details=self.budget_details,
        )
