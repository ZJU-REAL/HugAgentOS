"""Context items ↔ AgentScope messages: the only place the two meet."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from itertools import groupby
from typing import Any, Iterable, Optional, Sequence

from agentscope.message import Msg, TextBlock
from core.agent.constants import (
    CONTEXT_META_KEY,
    CONTEXT_SEQUENCE_STRIDE,
    SESSION_CONTEXT_META_KEY,
    VISIBILITY_MODEL,
)
from core.agent.context.items import ContextItem, ContextItemCache
from core.agent.context.messages import prompt_items, provenance
from core.foundation.harness.constants import (
    KIND_COMPACTION,
    KIND_USER_INPUT,
    POLICY_DROP,
    POLICY_HEAD_TAIL,
    POLICY_NEVER,
    STEP_KINDS,
)
from core.foundation.infra.immutable import thaw_json


def _block_payload(block: Any) -> Any:
    if isinstance(block, Mapping):
        return dict(block)
    if hasattr(block, "model_dump"):
        return block.model_dump(mode="json")
    return block


def _block_type(block: Any) -> str:
    if isinstance(block, Mapping):
        return str(block.get("type") or "")
    return str(getattr(block, "type", "") or "")


def _block_text(block: Any) -> str:
    if isinstance(block, Mapping):
        return str(block.get("text") or "")
    return str(getattr(block, "text", "") or "")


# A user text block equal to the agent summary is the compaction item it stands for.
_COMPACTION_DEFAULTS = {
    "kind": KIND_COMPACTION,
    "origin": "harness:compaction",
    "trust": "system",
    "priority": 850,
    "truncation_policy": POLICY_HEAD_TAIL,
    "render_role": "user",
}


_TOOL_BLOCKS = frozenset({"tool_call", "tool_result"})


class _RequestStructure:
    """Which blocks of one request belong together, found while walking it in order.

    One ReAct step = what the model produced in one response plus the
    results of the tool calls in it. A step opens on the first thinking,
    text or tool_call block after a tool result (or after any other
    message) and its results join it through the pending call ids. This
    is the same boundary the reasoning-echo formatter flushes on.
    """

    def __init__(self) -> None:
        self._occurrences: dict[str, int] = {}
        self._open_calls: dict[str, list[str]] = {}
        self._orphans: dict[str, int] = {}
        self._step: Optional[str] = None
        self._step_closed = False
        self._step_of_call: dict[str, str] = {}

    def pair_id(self, block_type: str, raw_id: str) -> str:
        """Identity shared by a tool call and its result; ids may repeat across the history."""
        if block_type == "tool_call":
            occurrence = self._occurrences[raw_id] = self._occurrences.get(raw_id, 0) + 1
            pair = f"{raw_id}#{occurrence}"
            self._open_calls.setdefault(raw_id, []).append(pair)
            return pair
        # The oldest open call with this id, or a unique orphan id.
        if waiting := self._open_calls.get(raw_id):
            return waiting.pop(0)
        orphan = self._orphans[raw_id] = self._orphans.get(raw_id, 0) + 1
        return f"{raw_id}#orphan-result-{orphan}"

    def unit_id(self, block_type: str, kind: str, item_id: str, pair_id: str, position: str) -> str:
        """The unit the block is kept or dropped with."""
        if block_type == "tool_result":
            self._step_closed = True
            return self._step_of_call.pop(pair_id, f"orphan:{item_id}")
        if kind not in STEP_KINDS:
            self._step, self._step_closed = None, False
            self._step_of_call.clear()
            return f"item:{item_id}"
        if self._step is None or self._step_closed:
            self._step, self._step_closed = f"step:{position}", False
        if block_type == "tool_call":
            self._step_of_call[pair_id] = self._step
        return self._step


class AgentScopeContextAdapter:
    """Reads a request's messages as context items and renders the chosen items as messages.

    One instance serves one agent's successive requests: its item cache makes
    each translation pay only for the blocks that changed since the last one.
    """

    def __init__(self) -> None:
        self._items = ContextItemCache()
        # Items of the latest translation and the SDK block each came from.
        self._sources: dict[int, tuple[ContextItem, Any]] = {}

    @staticmethod
    def metadata_entries(message: Msg) -> list[Mapping[str, Any]]:
        """The provenance recorded for the message's blocks, by block position."""
        metadata = getattr(message, "metadata", None) or {}
        raw = metadata.get(CONTEXT_META_KEY) if isinstance(metadata, Mapping) else None
        return (
            [entry for entry in raw if isinstance(entry, Mapping)] if isinstance(raw, list) else []
        )

    def items_from_messages(
        self,
        messages: Sequence[Msg],
        *,
        summary_text: Any = None,
        promote_latest_user: bool = True,
    ) -> list[ContextItem]:
        items: list[ContextItem] = []
        structure = _RequestStructure()
        sources: dict[int, tuple[ContextItem, Any]] = {}
        for message_index, message in enumerate(messages):
            entries = self.metadata_entries(message)
            for block_index, block in enumerate(getattr(message, "content", None) or []):
                item = self._item(
                    message,
                    block,
                    entries[block_index] if block_index < len(entries) else {},
                    position=(message_index, block_index),
                    structure=structure,
                    summary=str(summary_text or ""),
                )
                items.append(item)
                if hasattr(block, "model_dump"):
                    sources[id(item)] = (item, block)
        self._items.end_pass()
        if promote_latest_user:
            _promote_latest_user(items, sources)
        self._sources = sources
        return items

    def _item(
        self,
        message: Msg,
        block: Any,
        explicit: Mapping[str, Any],
        *,
        position: tuple[int, int],
        structure: _RequestStructure,
        summary: str,
    ) -> ContextItem:
        """One content block as a context item; ``explicit`` is its recorded provenance."""
        message_index, block_index = position
        role = str(getattr(message, "role", "user") or "user")
        block_type = _block_type(block)
        payload = _block_text(block) if block_type == "text" else _block_payload(block)
        defaults = provenance.defaults(role, block_type)
        if not explicit and summary and role == "user" and payload == summary:
            defaults = {**defaults, **_COMPACTION_DEFAULTS}

        is_tool = block_type in _TOOL_BLOCKS
        pair_id = str(explicit.get("pair_id") or "")
        if is_tool and isinstance(payload, Mapping) and (raw_id := str(payload.get("id"))):
            pair_id = structure.pair_id(block_type, raw_id)
        item_id = f"message:{message_index}:block:{block_index}"
        if is_tool:
            item_id = f"{item_id}:{block_type}:{pair_id}"
        else:
            item_id = str(explicit.get("item_id") or item_id)
        policy = provenance.resolve_provenance(
            explicit,
            defaults,
            block_type,
            default_seq=message_index * CONTEXT_SEQUENCE_STRIDE + block_index,
        )
        return self._items.create(
            item_id=item_id,
            content=payload,
            **policy,
            # The outer message carries the actual transport name.
            # Persisted manifests contain only its hash.
            render_name=str(getattr(message, "name", role) or role),
            pair_id=pair_id,
            message_group=str(explicit.get("message_group") or f"message:{message_index}"),
            unit_id=structure.unit_id(
                block_type, policy["kind"], item_id, pair_id, f"{message_index}:{block_index}"
            ),
            content_ref=str(explicit["content_ref"]) if explicit.get("content_ref") else None,
            content_hash=str(explicit["content_hash"]) if explicit.get("content_hash") else None,
            token_estimate=(
                int(explicit["token_estimate"])
                if explicit.get("token_estimate") is not None
                else None
            ),
        )

    def items_from_session_dict(
        self,
        message: Mapping[str, Any],
        *,
        created_seq: int,
    ) -> list[ContextItem]:
        role = provenance.alias_role(str(message.get("role") or "user"))
        blocks = provenance.content_blocks(message.get("content"))
        explicit = message.get(SESSION_CONTEXT_META_KEY)
        metadata_entries = [dict(explicit) for _ in blocks] if isinstance(explicit, Mapping) else []
        msg = Msg(
            name=str(message.get("name") or role),
            role=provenance.message_role(role),
            content=blocks,
            metadata={CONTEXT_META_KEY: metadata_entries} if metadata_entries else {},
        )
        # A persisted row is converted in isolation, so it cannot know whether
        # it is the current user instruction. Promotion happens once, later,
        # when ManifestBoundAgent sees the complete final request.
        items = self.items_from_messages([msg], promote_latest_user=False)
        has_explicit_seq = isinstance(explicit, Mapping) and explicit.get("created_seq") is not None
        return [
            replace(
                item,
                item_id=(
                    item.item_id
                    if isinstance(explicit, Mapping) and explicit.get("item_id")
                    else f"session:{created_seq}:block:{index}"
                ),
                created_seq=(
                    item.created_seq
                    if has_explicit_seq
                    else created_seq * CONTEXT_SEQUENCE_STRIDE + index
                ),
                message_group=f"session:{created_seq}",
                unit_id=f"session:{created_seq}:{item.unit_id}",
            )
            for index, item in enumerate(items)
        ]

    def messages_from_items(self, items: Iterable[ContextItem]) -> list[Msg]:
        visible = (item for item in items if item.visibility == VISIBILITY_MODEL)
        messages = []
        for (_, role), group in groupby(visible, lambda i: (i.message_group, i.render_role)):
            if message := self._message(role, list(group)):
                messages.append(message)
        return messages

    def _message(self, role: str, items: list[ContextItem]) -> Optional[Msg]:
        blocks: list[Any] = []
        manifests: list[dict[str, Any]] = []
        for item in items:
            source = self._sources.get(id(item))
            if source is not None and source[0] is item:
                # Carried through assembly unchanged: the block it was
                # read from already is its rendering. No copy, no
                # re-validation — the same objects AgentScope itself
                # would hand the model.
                blocks.append(source[1])
                manifests.append(item.to_manifest())
                continue
            for block, manifest in _rendered_blocks(item):
                blocks.append(block)
                manifests.append(manifest)
        if not blocks:
            return None
        return Msg(
            name=str(items[0].render_name or role),
            role=role,
            content=blocks,
            metadata={CONTEXT_META_KEY: manifests},
        )

    def reference_items_from_execution_manifest(self, manifest: Any) -> list[ContextItem]:
        return prompt_items.reference_items_from_execution_manifest(manifest)


def _promote_latest_user(
    items: list[ContextItem], sources: dict[int, tuple[ContextItem, Any]]
) -> None:
    """Make the latest real user instruction a hard inclusion.

    Memory and reminders may render as user for compatibility but keep distinct kind.
    """
    index = next((i for i in reversed(range(len(items))) if items[i].kind == KIND_USER_INPUT), None)
    if index is None:
        return
    source = sources.pop(id(items[index]), None)
    promoted = items[index] = replace(
        items[index], priority=max(900, items[index].priority), truncation_policy=POLICY_NEVER
    )
    if source is not None:
        sources[id(promoted)] = (promoted, source[1])


def _rendered_blocks(item: ContextItem) -> Iterable[tuple[Any, dict[str, Any]]]:
    """The message blocks an item renders as, each with its manifest entry."""
    content = thaw_json(item.content)
    if isinstance(content, str):
        yield TextBlock(type="text", text=content), item.to_manifest()
    elif isinstance(content, Mapping):
        yield dict(content), item.to_manifest()
    elif isinstance(content, list):
        for index, block in enumerate(content):
            block_type = _block_type(block)
            part = replace(
                item,
                item_id=f"{item.item_id}:block:{index}",
                truncation_policy=POLICY_DROP if block_type == "data" else item.truncation_policy,
            ).with_content(_block_text(block) if block_type == "text" else _block_payload(block))
            yield block, part.to_manifest()
    elif content is not None:
        text = str(content)
        yield TextBlock(type="text", text=text), item.with_content(text).to_manifest()
