"""Persistence contract for the configuration cache."""
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("store", error="System configuration persistence is not registered")
configuration_registration = _slot.accessor()
register_system_configuration_store = _slot.register
system_configuration_store = _slot.require
