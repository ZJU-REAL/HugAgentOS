"""Whose account this host works for, supplied by the desktop host; a cloud host registers nothing.

Three questions: who sends a request (asked before the cookie session), which local user the
capability installations belong to, and the cloud sign-in that outgoing calls carry.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from core.foundation.harness.registry.slots import BundleSlot, SingleSlot

# ── The user behind a request ───────────────────────────────────

_authentication = BundleSlot("claims", "resolver")
authentication_state = _authentication.accessor()


def register_host_authentication(
    claims: Callable[[Any], bool], resolver: Callable[[Any, Any], Any]
) -> None:
    _authentication.set_fields(claims=claims, resolver=resolver)


def host_user_resolver(request) -> Callable[[Any, Any], Any] | None:
    """The host resolver when one is registered and claims ``request``, else None."""
    claims = _authentication.claims
    return _authentication.resolver if claims is not None and claims(request) else None


# ── The account of local capability installations ───────────────

_account = SingleSlot("provider")
register_execution_account = _account.register
current_account_profile = _account.forward("current_account_profile", default=None)
current_local_user_id = _account.forward("current_local_user_id", default=None)
account_authorized_for = _account.forward("account_authorized_for", bool_result=True)

# ── The cloud sign-in ───────────────────────────────────────────

_identity = SingleSlot("provider", error="Execution identity provider is not registered")
register_execution_identity = _identity.register
get_state = _identity.forward("get_state", default=None)
require_current_account = _identity.forward("require_current_account")
ensure_current_authorization = _identity.forward("ensure_current_authorization")
cloud_headers = _identity.forward("cloud_headers")
account_scope = _identity.forward("account_scope")
clear_state = _identity.forward("clear_state")
context_headers = _identity.forward("context_headers", default_factory=dict)
notify_cloud_changed = _identity.forward("notify_cloud_changed")


def state_fingerprint(state: dict[str, Any] | None) -> str:
    if state is None and _identity.get() is None:
        return ""
    return _identity.require().state_fingerprint(state)
