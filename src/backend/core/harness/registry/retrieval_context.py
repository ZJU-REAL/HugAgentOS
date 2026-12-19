"""External retrieval context supplied by an installed domain."""
from __future__ import annotations
from core.harness.registry._slot import BundleSlot

_slot = BundleSlot("provider", "access_filter")
registration_state = _slot.accessor()


def register_retrieval_context(provider) -> None:
    _slot.provider = provider


def register_retrieval_access_filter(provider) -> None:
    _slot.access_filter = provider


runtime_request_context = _slot.call_field("provider", default_factory=lambda: ({}, {}))
filter_accessible_kb_ids = _slot.call_field("access_filter", "Retrieval access policy is not registered")
