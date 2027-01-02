"""Shared SandboxCredentials hook factory for CLI integrations."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Any, Callable, Optional, Tuple, Type

from core.foundation.harness.registry import SandboxCredentials, register_sandbox_credentials


def make_sandbox_credentials_hooks(
    *,
    name: str,
    credentials_cls: Type[Any],
    mounts_fn: Callable[[Optional[str]], list[Any]],
    command_marker: str,
    prepare_order: int,
    environment: Optional[Callable[[], Any]] = None,
    with_persist: bool = False,
    command_scope: Optional[Callable[[str, str], AbstractAsyncContextManager]] = None,
) -> Tuple[Callable[..., Any], ...]:
    """Build ``(state, prepare, [persist,] register)`` hooks for a CLI integration."""

    def state(host):
        return host.credential_state(name, lambda: credentials_cls(host.credential_request_timeout))

    async def prepare(host, sandbox, user_id, script):
        if command_marker in (script or ""):
            await state(host).ensure(sandbox, user_id)

    async def persist(host, sandbox, user_id, script):
        if command_marker in (script or ""):
            await state(host).persist(sandbox, user_id)

    def register():
        kwargs: dict[str, Any] = {
            "mounts": mounts_fn,
            "before_command": prepare,
            "prepare_order": prepare_order,
            "command_scope": command_scope,
        }
        if environment is not None:
            kwargs["environment"] = environment
        if with_persist:
            kwargs["after_command"] = persist
        register_sandbox_credentials(SandboxCredentials(name, **kwargs))

    if with_persist:
        return state, prepare, persist, register
    return state, prepare, register
