"""Assemble context items into the window sent to the model."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import replace
from typing import Any, Iterable, Mapping, Optional, Sequence

from core.harness.execution_manifest import CanonicalDocument
from core.llm.constants import (
    CONTEXT_SCHEMA_VERSION, CONVERSATION_KINDS, KIND_TOOL_CALL, KIND_TOOL_RESULT, KIND_USER_INPUT,
    POLICY_HEAD_TAIL, POLICY_NEVER, POLICY_TAIL, STEP_KINDS, TOOL_KINDS,
    VISIBILITY_MANIFEST_ONLY, VISIBILITY_MODEL,
)
from core.llm.context import content
from core.llm.context.items import ContextAssembly, ContextItem

logger = logging.getLogger(__name__)


class ContextAssembler:
    """Explicit, unit-level context selection preserving arrival order and ReAct step integrity."""

    def __init__(self, *, total_budget: int, budget_details: Optional[Mapping[str, int]] = None) -> None:
        self.total_budget = max(0, int(total_budget))
        self.budget_details = {str(k): max(0, int(v)) for k, v in sorted((budget_details or {}).items())}

    @staticmethod
    def _mandatory(item: ContextItem) -> bool:
        if item.visibility == VISIBILITY_MANIFEST_ONLY:
            return True
        return item.kind not in STEP_KINDS and item.truncation_policy == POLICY_NEVER

    @staticmethod
    def _unit_key(items: Sequence[ContextItem]) -> tuple[Any, ...]:
        return (-max(i.priority for i in items), -max(i.created_seq for i in items), tuple(sorted(i.item_id for i in items)))

    @staticmethod
    def _tokens(item: ContextItem) -> int:
        return 0 if item.visibility == VISIBILITY_MANIFEST_ONLY else item.token_estimate

    def _cap_item(self, item: ContextItem, records: dict[str, dict[str, Any]]) -> Optional[ContextItem]:
        original = item.token_estimate
        budget = item.token_budget + sum(content.estimate_context_tokens(b) for b in content.tool_result_images(item.content))
        if item.visibility == VISIBILITY_MANIFEST_ONLY or item.truncation_policy == POLICY_NEVER or original <= budget:
            records[item.item_id] = {"action": "included", "original_tokens": original, "final_tokens": original}
            return item
        if item.truncation_policy in {POLICY_HEAD_TAIL, POLICY_TAIL} and item.token_budget > 0:
            target = budget
            capped = item.with_content(content.truncate_content(item.content, target, item.truncation_policy))
            while capped.token_estimate > budget and target > 1:
                target = max(1, target - (capped.token_estimate - budget))
                capped = item.with_content(content.truncate_content(item.content, target, item.truncation_policy))
            if capped.token_estimate <= budget:
                records[item.item_id] = {"action": "truncated", "original_tokens": original, "final_tokens": capped.token_estimate}
                return capped
        if item.kind == KIND_TOOL_RESULT:
            pruned = item.with_content(content.prune_tool_output(item.content, original))
            logger.warning("[context] tool result %s cannot fit its %d-token budget (%d tokens); sent as a placeholder", item.item_id, budget, original)
            records[item.item_id] = {"action": "pruned", "reason": "item_budget", "original_tokens": original, "final_tokens": pruned.token_estimate}
            return pruned
        records[item.item_id] = {"action": "excluded", "reason": "item_budget", "original_tokens": original, "final_tokens": 0}
        return None

    @staticmethod
    def _tool_pairs_balanced(unit: Sequence[ContextItem]) -> bool:
        pairs: dict[str, list[ContextItem]] = {}
        for item in unit:
            if item.kind in TOOL_KINDS:
                if not item.pair_id:
                    return False
                pairs.setdefault(item.pair_id, []).append(item)
        for pair_items in pairs.values():
            calls = sum(1 for i in pair_items if i.kind == KIND_TOOL_CALL)
            results = sum(1 for i in pair_items if i.kind == KIND_TOOL_RESULT)
            if not calls or calls != results:
                return False
        return True

    def assemble(self, items: Iterable[ContextItem]) -> ContextAssembly:
        original_items = list(items)
        duplicates = sorted(
            item_id
            for item_id, count in Counter(item.item_id for item in original_items).items()
            if count > 1
        )
        if duplicates:
            raise ValueError(f"context item_id values must be unique: {duplicates}")
        arrival = {i.item_id: idx for idx, i in enumerate(original_items)}
        records: dict[str, dict[str, Any]] = {}
        excluded: list[ContextItem] = []

        capped: list[ContextItem] = []
        for item in original_items:
            if (candidate := self._cap_item(item, records)) is None:
                excluded.append(item)
            else:
                capped.append(candidate)

        call_units: dict[str, str] = {}
        ambiguous_pairs: set[str] = set()
        for item in capped:
            if item.kind == KIND_TOOL_CALL and item.pair_id:
                if call_units.get(item.pair_id, item.unit_id) != item.unit_id:
                    ambiguous_pairs.add(item.pair_id)
                call_units[item.pair_id] = item.unit_id
        units: dict[str, list[ContextItem]] = {}
        for candidate in capped:
            if candidate.kind in TOOL_KINDS and candidate.pair_id in ambiguous_pairs:
                records[candidate.item_id].update(action="excluded", reason="malformed_tool_pair", final_tokens=0)
                excluded.append(candidate)
                continue
            if (
                candidate.kind == KIND_TOOL_RESULT
                and candidate.pair_id in call_units
                and candidate.unit_id != call_units[candidate.pair_id]
            ):
                candidate = replace(candidate, unit_id=call_units[candidate.pair_id])
            units.setdefault(candidate.unit_id, []).append(candidate)

        request_index = -1
        for item in original_items:
            if item.kind == KIND_USER_INPUT and item.truncation_policy == POLICY_NEVER and item.visibility == VISIBILITY_MODEL:
                request_index = arrival[item.item_id]

        def unit_start(unit: Sequence[ContextItem]) -> int:
            return min(arrival[i.item_id] for i in unit)

        mandatory: list[list[ContextItem]] = []
        protected: list[list[ContextItem]] = []
        aside: list[list[ContextItem]] = []
        conversation: list[list[ContextItem]] = []
        for unit in units.values():
            is_step = any(i.kind in STEP_KINDS for i in unit)
            if any(self._mandatory(i) for i in unit):
                mandatory.append(unit)
            elif is_step and request_index >= 0 and unit_start(unit) > request_index:
                protected.append(unit)
            elif not self._tool_pairs_balanced(unit):
                for item in unit:
                    records[item.item_id].update(action="excluded", reason="malformed_tool_pair", final_tokens=0)
                    excluded.append(item)
            elif all(i.kind in CONVERSATION_KINDS for i in unit):
                conversation.append(unit)
            else:
                aside.append(unit)

        mandatory.sort(key=unit_start)
        protected.sort(key=unit_start)
        conversation.sort(key=unit_start)
        aside.sort(key=self._unit_key)

        def unit_tokens(unit: Sequence[ContextItem]) -> int:
            return sum(self._tokens(i) for i in unit)

        included: list[ContextItem] = []
        used = 0
        for unit in mandatory + protected:
            included.extend(unit)
            used += unit_tokens(unit)
        over_budget = used > self.total_budget

        for unit in aside:
            tokens, remaining = unit_tokens(unit), max(0, self.total_budget - used)
            if tokens <= remaining:
                included.extend(unit)
                used += tokens
                continue
            item = unit[0]
            if len(unit) == 1 and remaining > 0 and item.truncation_policy in {POLICY_HEAD_TAIL, POLICY_TAIL}:
                shrunk = item.with_content(content.truncate_content(item.content, remaining, item.truncation_policy))
                if self._tokens(shrunk) < self._tokens(item) and self._tokens(shrunk) <= remaining:
                    records[item.item_id].update(action="truncated", final_tokens=shrunk.token_estimate)
                    included.append(shrunk)
                    used += self._tokens(shrunk)
                    continue
            for item in unit:
                records[item.item_id].update(action="excluded", reason="budget", final_tokens=0)
                excluded.append(item)

        pruned_items = 0
        conversation_tokens = sum(unit_tokens(u) for u in conversation)
        if used + conversation_tokens > self.total_budget:
            for unit in conversation:
                if used + conversation_tokens <= self.total_budget:
                    break
                for index, item in enumerate(unit):
                    if used + conversation_tokens <= self.total_budget:
                        break
                    if item.kind != KIND_TOOL_RESULT or item.truncation_policy == POLICY_NEVER:
                        continue
                    pruned = item.with_content(content.prune_tool_output(item.content, item.token_estimate))
                    if self._tokens(pruned) >= self._tokens(item):
                        continue
                    conversation_tokens -= self._tokens(item) - self._tokens(pruned)
                    unit[index] = pruned
                    records[item.item_id].update(action="pruned", final_tokens=pruned.token_estimate)
                    pruned_items += 1
        cut_units = 0
        while conversation and used + conversation_tokens > self.total_budget:
            dropped = conversation.pop(0)
            conversation_tokens -= unit_tokens(dropped)
            cut_units += 1
            for item in dropped:
                records[item.item_id].update(action="excluded", reason="budget_cut", final_tokens=0)
                excluded.append(item)
        for unit in conversation:
            included.extend(unit)
            used += unit_tokens(unit)

        included.sort(key=lambda i: arrival[i.item_id])
        excluded = sorted({i.item_id: i for i in excluded}.values(), key=lambda i: arrival[i.item_id])

        included_manifest, excluded_manifest = [], []
        final_by_id = {i.item_id: i for i in included}
        for original in original_items:
            final = final_by_id.get(original.item_id, original)
            entry = {**final.to_manifest(), **(records.get(original.item_id) or {})}
            (included_manifest if original.item_id in final_by_id else excluded_manifest).append(entry)

        payload: dict[str, Any] = {
            "schema_version": CONTEXT_SCHEMA_VERSION, "total_budget": self.total_budget,
            "used_tokens": used, "over_budget": over_budget, "protected_units": len(protected),
            "cut_units": cut_units, "pruned_items": pruned_items,
            "included": included_manifest, "excluded": excluded_manifest,
        }
        if self.budget_details:
            payload["budget_details"] = dict(self.budget_details)
        return ContextAssembly(
            included=tuple(included), excluded=tuple(excluded),
            document=CanonicalDocument.of_json_data(payload), payload=payload,
            used_tokens=used, total_budget=self.total_budget,
            over_budget=over_budget, cut_units=cut_units, pruned_items=pruned_items,
            budget_details=self.budget_details,
        )
