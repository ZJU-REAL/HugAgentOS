"""Authorized capability revision snapshots supplied by the installed host."""
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("provider", error="Capability revision service is not registered")
revision_registration = _slot.accessor()
register_capability_revisions = _slot.register
capability_revisions = _slot.require
