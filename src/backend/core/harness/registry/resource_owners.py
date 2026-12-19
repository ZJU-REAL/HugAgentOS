"""Installed application owners supply policy for generic plugin resources."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Callable
from core.harness.registry._slot import SingleSlot


@dataclass(frozen=True)
class ResourceOwner:
    binding: Callable[..., Any]
    resolve_installation: Callable[..., Any]
    exact_installation: Callable[..., Any]
    authorize: Callable[..., Any]
    observe: Callable[..., Any]
    record: Callable[..., Any]
    renew: Callable[..., Any]
    arm: Callable[..., Any]
    invalidate: Callable[..., Any]
    sweep: Callable[..., Any]
    collect: Callable[..., Any]
    create: Callable[..., Any]
    owned: Callable[..., Any]
    lease: Callable[..., Any]
    reserve: Callable[..., Any]
    close: Callable[..., Any]
    revoke_session: Callable[..., Any]


_slot = SingleSlot("owner", error="Host must register the application resource owner")
registration_state = _slot.accessor()
register_resource_owner = _slot.register
resource_owner = _slot.require
