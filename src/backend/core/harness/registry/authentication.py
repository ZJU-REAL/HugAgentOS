"""Optional host authentication before the ordinary cookie/session resolver."""
from __future__ import annotations
from collections.abc import Callable
from typing import Any
from core.harness.registry._slot import BundleSlot

_slot = BundleSlot("claims", "resolver")
registration_state = _slot.accessor()


def register_host_authentication(
    claims: Callable[[Any], bool], resolver: Callable[[Any, Any], Any]
) -> None:
    """Install a host identity resolver."""
    _slot.set_fields(claims=claims, resolver=resolver)


def host_user_resolver(request) -> Callable[[Any, Any], Any] | None:
    """The host resolver when one is registered and claims ``request``, else None."""
    if _slot.resolver is None or _slot.claims is None or not _slot.claims(request):
        return None
    return _slot.resolver
