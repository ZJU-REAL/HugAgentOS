"""Top-level chat execution supplied to durable chat workers by the host."""
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("stream", error="Chat execution workflow is not registered")
chat_execution = _slot.accessor()
register_chat_execution = _slot.register
stream_chat_workflow = _slot.call_fn()
