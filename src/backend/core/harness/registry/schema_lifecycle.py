"""Synchronous installed-module lifecycle callbacks during local schema startup."""
from __future__ import annotations
from collections.abc import Callable, Iterable
from importlib import import_module
from core.harness.registry._slot import CollectionState

_state = CollectionState(callbacks=dict)
registration_state = _state.accessor()


def register_schema_lifecycle(name: str, callback: Callable[[], None]) -> None:
    _state.callbacks[name] = callback


def load_schema_lifecycle(installed: Iterable[str]) -> None:
    for package in installed:
        register = getattr(import_module(f"{package}.extension"), "register_schema", None)
        if register is not None:
            register()


def initialize_local_schema() -> None:
    for callback in tuple(_state.callbacks.values()):
        callback()
