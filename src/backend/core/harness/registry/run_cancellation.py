"""Run cancellation ports preserve the caller's transaction boundary."""
from core.harness.registry._slot import BundleSlot

_slot = BundleSlot("cancel", "cancel_in_session")
cancellation_services = _slot.accessor()


def register_run_cancellation(cancel, *, cancel_in_session) -> None:
    _slot.set_fields(cancel=cancel, cancel_in_session=cancel_in_session)


cancel_run = _slot.call_field("cancel", "Run cancellation service is not registered", is_async=True)
cancel_run_in_session = _slot.call_field("cancel_in_session", "Transactional run cancellation service is not registered")
