"""Marketplace-owned listings, grants and installation operations."""
from __future__ import annotations
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("provider", error="Host must register the marketplace catalog")
registration_state = _slot.accessor()
register_marketplace_catalog = _slot.register
marketplace_catalog = _slot.require
