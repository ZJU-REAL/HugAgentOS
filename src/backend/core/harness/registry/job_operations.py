"""Host binding for scoped job action operations."""
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("factory", error="Job operations are not registered")
job_registration = _slot.accessor()
register_job_operations = _slot.register
job_operations = _slot.call_fn()
