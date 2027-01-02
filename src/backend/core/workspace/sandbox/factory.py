"""Process-wide sandbox provider selected by ``settings.sandbox.provider``."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from core.foundation.config.settings import settings
from core.workspace.sandbox.protocol import OrdinarySandboxProvider
from core.workspace.sandbox.sessions.router import SessionSandboxRouter

logger = logging.getLogger(__name__)


def _build_provider(kind: str) -> OrdinarySandboxProvider:
    """Only the selected provider is imported: the others need SDKs this deployment may lack."""
    if kind == "script_runner":
        from core.workspace.sandbox.providers.script_runner import ScriptRunnerProvider

        return ScriptRunnerProvider()
    if kind == "opensandbox":
        from core.workspace.sandbox.providers.edition import PersistentSandboxProvider

        return PersistentSandboxProvider()
    if kind == "cube":
        from core.workspace.sandbox.providers.cube.provider import CubeSandboxProvider

        return CubeSandboxProvider()
    raise ValueError(f"未知 SANDBOX_PROVIDER: {kind!r}，可选: script_runner / opensandbox / cube")


def get_sandbox_provider() -> OrdinarySandboxProvider:
    state = process_state()
    if state.provider is None:
        state.provider = _build_provider(settings.sandbox.provider)
        logger.info("[sandbox] activated provider=%s", state.provider.name)
    return SessionSandboxRouter(state.provider)


def reset_provider_cache() -> None:
    """For testing use only."""
    process_state().provider = None


@dataclass
class FactoryState:
    provider: OrdinarySandboxProvider | None = None


_STATE = FactoryState()


def process_state() -> FactoryState:
    return _STATE
