"""Optional feature modules that plug into core through registered hooks.

Core never imports a module's implementation. A module contributes behaviour by
registering hooks from its ``setup()`` at startup; when the module is disabled
it registers nothing and core behaves as if the module were not installed.

Shared modules are loaded in every edition. Additional modules are an edition concern
(``core.foundation.harness.registry.edition``); whether an installed module is switched on is the
module's own decision, usually an env flag read inside its ``setup()``.

``extension_points`` holds the tables modules fill in. The other files are the ports of one
subject each: a lower package calls a function there, and whoever is above it registers the
implementation at startup. They are built from ``slots``.
"""

from __future__ import annotations

from collections.abc import Iterable
from importlib import import_module

from core.foundation.harness.registry import edition
from core.foundation.harness.registry.extension_points import (
    AgentProfile,
    NativeToolContext,
    SandboxCredentials,
    account_capability_visible,
    agent_profile,
    channel_routes,
    hook_specs,
    install_tools,
    is_enabled,
    lifecycle_hooks,
    mark_enabled,
    register_account_capability,
    register_agent_profile,
    register_channel_route,
    register_hook_factory,
    register_lifecycle,
    register_router,
    register_sandbox_credentials,
    register_sandbox_route,
    register_tool,
    routers,
    sandbox_credentials,
    sandbox_route,
)
from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)

_loaded = False


def load_models(installed: Iterable[str]) -> None:
    """Register installed schemas independently of runtime enablement."""
    for package in installed:
        import_module(f"{package}.models")


def load_schema_lifecycle(installed: Iterable[str]) -> None:
    """Let the installed modules register the upgrades of their own local tables."""
    for package in installed:
        register = getattr(import_module(f"{package}.extension"), "register_schema", None)
        if register is not None:
            register()


def load_extensions(installed: Iterable[str]) -> None:
    """Import shared and edition modules and let each register itself. Idempotent."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    installed = tuple(installed)
    load_models(installed)
    load_schema_lifecycle(installed)
    for module_name in (*(f"{name}.extension" for name in installed), *edition.EDITION_EXTENSIONS):
        module = import_module(module_name)
        if module.setup():
            mark_enabled(module.NAME)
            logger.info("extension_enabled", extension=module.NAME)
        else:
            logger.info("extension_disabled", extension=module.NAME)


__all__ = [
    "AgentProfile",
    "NativeToolContext",
    "SandboxCredentials",
    "account_capability_visible",
    "agent_profile",
    "channel_routes",
    "hook_specs",
    "install_tools",
    "is_enabled",
    "lifecycle_hooks",
    "load_extensions",
    "load_models",
    "load_schema_lifecycle",
    "register_account_capability",
    "register_agent_profile",
    "register_channel_route",
    "register_hook_factory",
    "register_lifecycle",
    "register_router",
    "register_sandbox_credentials",
    "register_sandbox_route",
    "register_tool",
    "routers",
    "sandbox_credentials",
    "sandbox_route",
]
