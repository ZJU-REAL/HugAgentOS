"""Context items and their provenance metadata."""
from __future__ import annotations
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from collections.abc import Mapping
from typing import Any, Hashable, Optional
from core.foundation.infra.immutable import FrozenDict, freeze_json
from core.foundation.harness.execution_manifest import CanonicalDocument, stable_hash
from core.agent.context.content import (
    PassMemo,
    content_key,
    estimate_normalized_tokens,
    normalize_context_content,
)
from core.agent.constants import SESSION_CONTEXT_META_KEY, VISIBILITY_MODEL
from core.foundation.harness.constants import POLICY_DROP, POLICY_HEAD_TAIL


@dataclass(frozen=True)
class ContentFacts:
    """Everything the IR derives from one piece of content, derived once."""

    content: Any
    content_hash: str
    token_estimate: int

    @classmethod
    def of(cls, content: Any) -> "ContentFacts":
        normalized = normalize_context_content(content)
        return cls(
            content=freeze_json(normalized),
            content_hash=stable_hash(normalized),
            token_estimate=estimate_normalized_tokens(normalized),
        )

    @property
    def is_data(self) -> bool:
        return isinstance(self.content, Mapping) and str(self.content.get("type") or "") == "data"


@lru_cache
def _name_hash(name: str) -> str:
    return stable_hash(name)

@dataclass(frozen=True)
class ContextItem:
    item_id: str
    kind: str
    origin: str
    trust: str
    visibility: str
    priority: int
    token_budget: int
    truncation_policy: str
    content_ref: str
    content_hash: str
    cache_class: str
    created_seq: int
    token_estimate: int
    render_role: str = "user"
    render_name: str = ""
    pair_id: str = ""
    message_group: str = ""
    unit_id: str = ""
    content: Any = field(default=None, repr=False, compare=False)
    metadata: Mapping[str, Any] = field(
        default_factory=FrozenDict, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "content", freeze_json(self.content))
        object.__setattr__(self, "metadata", freeze_json(self.metadata or {}))

    @classmethod
    def create(cls, *, content: Any, **fields: Any) -> "ContextItem":
        """Build an item from raw content; ``fields`` are those of ``from_facts``."""
        return cls.from_facts(ContentFacts.of(content), **fields)

    @classmethod
    def from_facts(
        cls,
        facts: ContentFacts,
        *,
        item_id: str,
        kind: str,
        origin: str,
        trust: str,
        visibility: str,
        priority: int,
        token_budget: int,
        truncation_policy: str,
        cache_class: str,
        created_seq: int,
        render_role: str = "user",
        pair_id: str = "",
        message_group: str = "",
        unit_id: str = "",
        content_ref: Optional[str] = None,
        content_hash: Optional[str] = None,
        token_estimate: Optional[int] = None,
        render_name: str = "",
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> "ContextItem":
        if facts.is_data:
            truncation_policy = POLICY_DROP
        computed_hash = facts.content_hash
        supplied_hash = str(content_hash or "")
        external_reference = facts.content is None and bool(supplied_hash)
        digest = supplied_hash if external_reference else computed_hash
        estimate = (
            max(0, int(token_estimate or 0)) if external_reference else facts.token_estimate
        )
        reference = (
            str(content_ref)
            if content_ref is not None
            and (external_reference or supplied_hash == computed_hash)
            else f"sha256:{digest}"
        )
        return cls(
            item_id=str(item_id),
            kind=str(kind),
            origin=str(origin),
            trust=str(trust),
            visibility=str(visibility),
            priority=int(priority),
            token_budget=max(0, int(token_budget)),
            truncation_policy=str(truncation_policy),
            content_ref=reference,
            content_hash=digest,
            cache_class=str(cache_class),
            created_seq=int(created_seq),
            token_estimate=estimate,
            render_role=str(render_role),
            render_name=str(render_name or ""),
            pair_id=str(pair_id or ""),
            message_group=str(message_group or f"item:{item_id}"),
            unit_id=str(unit_id or f"item:{item_id}"),
            content=facts.content,
            metadata=metadata or {},
        )

    def with_content(self, content: Any) -> "ContextItem":
        facts = ContentFacts.of(content)
        return replace(
            self,
            content=facts.content,
            content_hash=facts.content_hash,
            content_ref=f"sha256:{facts.content_hash}",
            token_estimate=facts.token_estimate,
        )

    @cached_property
    def _manifest_entry(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "kind": self.kind,
            "origin": self.origin,
            "trust": self.trust,
            "visibility": self.visibility,
            "priority": self.priority,
            "token_budget": self.token_budget,
            "truncation_policy": self.truncation_policy,
            "content_ref": self.content_ref,
            "content_hash": self.content_hash,
            "cache_class": self.cache_class,
            "created_seq": self.created_seq,
            "token_estimate": self.token_estimate,
            "render_role": self.render_role,
            "render_name_hash": _name_hash(self.render_name),
            "pair_id": self.pair_id or None,
            "message_group": self.message_group,
            "unit_id": self.unit_id,
        }

    def to_manifest(self) -> dict[str, Any]:
        """This item's manifest entry; built once per (immutable) item."""
        return dict(self._manifest_entry)


class ContextItemCache:
    """Reuse the item built from equal inputs on the previous request.

    ``ContextItem.create`` is a pure function of its arguments, so it is
    memoized by their value: content facts by the content alone (a block that
    moved keeps its digest) and whole items by every argument (an unchanged
    block yields the very same immutable item, manifest entry included).
    Object identity is never trusted — a replaced or mutated block is a miss.
    """

    __slots__ = ("_facts", "_items")

    def __init__(self) -> None:
        self._facts: PassMemo[ContentFacts] = PassMemo()
        self._items: PassMemo[ContextItem] = PassMemo()

    def create(self, *, content: Any, **fields: Any) -> ContextItem:
        key = content_key(content)
        facts = self._facts.get(key, lambda: ContentFacts.of(content))
        item_key: Optional[Hashable] = None
        if key is not None and not fields.get("metadata"):
            fields.pop("metadata", None)
            try:
                item_key = (key, tuple(fields.items()))
                hash(item_key)
            except TypeError:
                item_key = None
        return self._items.get(item_key, lambda: ContextItem.from_facts(facts, **fields))

    def end_pass(self) -> None:
        self._facts.end_pass()
        self._items.end_pass()


def make_text_context_item(
    text: str,
    *,
    item_id: str,
    kind: str,
    origin: str,
    trust: str,
    created_seq: int,
    priority: int = 700,
    token_budget: int = 4_000,
    truncation_policy: str = POLICY_HEAD_TAIL,
    render_role: str = "user",
    cache_class: str = "dynamic",
) -> ContextItem:
    """Create a framework-neutral, explicitly-provenanced text item."""
    return ContextItem.create(
        item_id=item_id,
        kind=kind,
        origin=origin,
        trust=trust,
        visibility=VISIBILITY_MODEL,
        priority=priority,
        token_budget=token_budget,
        truncation_policy=truncation_policy,
        content=str(text or ""),
        cache_class=cache_class,
        created_seq=created_seq,
        render_role=render_role,
        render_name=render_role,
        message_group=item_id,
    )


def session_context_metadata(item: ContextItem) -> dict[str, Any]:
    """Carry provenance on a positional session row without stale identity/sequence."""
    payload = item.to_manifest()
    for key in (
        "item_id",
        "created_seq",
        "message_group",
        "unit_id",
        "content_ref",
        "content_hash",
        "token_estimate",
        "render_name_hash",
    ):
        payload.pop(key, None)
    return payload


def text_context_row(text: str, **item_fields: Any) -> dict[str, Any]:
    """A user-role history row carrying ``text`` and where it came from.

    ``item_fields`` are those of :func:`make_text_context_item`.
    """
    item = make_text_context_item(text, **item_fields)
    return {
        "role": "user",
        "content": text,
        SESSION_CONTEXT_META_KEY: session_context_metadata(item),
    }


@dataclass(frozen=True)
class ContextAssembly:
    included: tuple[ContextItem, ...]
    excluded: tuple[ContextItem, ...]
    document: CanonicalDocument = field(repr=False)
    # The object ``document`` was sealed from, for in-process readers. Read-only.
    payload: Mapping[str, Any] = field(repr=False, compare=False)
    used_tokens: int
    total_budget: int
    over_budget: bool = False
    cut_units: int = 0
    pruned_items: int = 0
    budget_details: Mapping[str, int] = field(default_factory=FrozenDict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "included", tuple(self.included))
        object.__setattr__(self, "excluded", tuple(self.excluded))
        object.__setattr__(self, "budget_details", freeze_json(self.budget_details or {}))

    @property
    def manifest_hash(self) -> str:
        return self.document.digest

    @property
    def manifest(self) -> dict[str, Any]:
        """Return a detached JSON-serializable copy of the audit manifest."""
        manifest = self.document.load()
        if not isinstance(manifest, dict):  # pragma: no cover - sealed from a dict
            raise TypeError("context manifest must decode to a dictionary")
        return manifest
