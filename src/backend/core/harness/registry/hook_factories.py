"""Per-run hooks contributed by installed modules."""
from __future__ import annotations
from collections.abc import Callable, Iterable, Iterator
from typing import TYPE_CHECKING, Any
from core.harness.registry._slot import BundleSlot, CollectionState

if TYPE_CHECKING:
    from core.harness.hooks import HookSpec

HookFactory = Callable[[Any], Iterable["HookSpec"]]

_state = CollectionState(factories=list)
registration_state = _state.accessor()

_run_slot = BundleSlot("steering", "command_completion")
run_hook_factories = _run_slot.accessor()


def register_hook_factory(factory: HookFactory) -> None:
    if factory not in _state.factories:
        _state.factories.append(factory)


def hook_specs(request: Any) -> Iterator[HookSpec]:
    for factory in tuple(_state.factories):
        yield from factory(request)


def register_run_hook_factories(*, steering, command_completion) -> None:
    _run_slot.set_fields(steering=steering, command_completion=command_completion)


create_steering_policy = _run_slot.call_field("steering", "Run steering policy is not registered")
command_completion_hooks = _run_slot.call_field("command_completion", "Command completion hooks are not registered")
