"""Composition contract for user-scoped history tools."""
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("factory", error="Chat history services are not registered")
history_registration = _slot.accessor()
register_chat_history = _slot.register
history_operations = _slot.call_fn()
