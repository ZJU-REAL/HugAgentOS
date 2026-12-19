"""Installed host implementation of local capability management."""
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("execute", error="Local capability manager is not registered")
manager_registration = _slot.accessor()
register_manager_executor = _slot.register
execute_manager = _slot.call_fn()
