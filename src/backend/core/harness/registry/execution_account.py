"""Host account authorization for account-scoped capability selection."""
from __future__ import annotations
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("provider")
registration_state = _slot.accessor()
register_execution_account = _slot.register
current_account_profile = _slot.forward("current_account_profile", default=None)
current_local_user_id = _slot.forward("current_local_user_id", default=None)
account_authorized_for = _slot.forward("account_authorized_for", bool_result=True)
