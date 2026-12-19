"""Source and upgrade contracts for plugin packages."""
from __future__ import annotations
from core.harness.registry._slot import CollectionState

_state = CollectionState(sources=dict, upgrade_policy=lambda: None)
registration_state = _state.accessor()


def register_package_source(name: str, source) -> None:
    _state.sources[name] = source


def package_source(name: str):
    return _state.sources[name]


def register_package_upgrade_policy(policy) -> None:
    _state.upgrade_policy = policy


def package_upgrade_policy():
    if _state.upgrade_policy is None:
        raise RuntimeError("Host must register the package upgrade policy before installing plugins")
    return _state.upgrade_policy
