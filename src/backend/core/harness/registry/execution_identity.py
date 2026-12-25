"""Host-owned execution identity state and account scoping."""
from __future__ import annotations
from typing import Any
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("provider", error="Execution identity provider is not registered")
registration_state = _slot.accessor()
register_execution_identity = _slot.register
require_provider = _slot.require
get_state = _slot.forward("get_state", default=None)
require_current_account = _slot.forward("require_current_account")
ensure_current_authorization = _slot.forward("ensure_current_authorization")
cloud_headers = _slot.forward("cloud_headers")
account_scope = _slot.forward("account_scope")
clear_state = _slot.forward("clear_state")
context_headers = _slot.forward("context_headers", default_factory=dict)
notify_cloud_changed = _slot.forward("notify_cloud_changed")


def state_fingerprint(state: dict[str, Any] | None) -> str:
    if state is None and _slot.get() is None:
        return ""
    return require_provider().state_fingerprint(state)
