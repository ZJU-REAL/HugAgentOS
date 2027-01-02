"""Shared isolated fixtures and provider fakes."""

from __future__ import annotations

import importlib
import sys
import types
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import dotenv


def _reload_with_env(monkeypatch, provider_module, env):
    """Rebuild the frozen settings, one provider module and the factory from ``env``."""
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    # settings.py loads the project's .env by itself, which would leak deployment config.
    monkeypatch.setattr(dotenv, "dotenv_values", lambda *a, **k: {})
    names = ("core.foundation.config.settings", provider_module, "core.workspace.sandbox.factory")
    return [importlib.reload(importlib.import_module(name)) for name in names][-1]


def _reload_settings_and_factory(monkeypatch, **env):
    return _reload_with_env(monkeypatch, "core.workspace.sandbox.providers.script_runner", env)


def _reload_cube(monkeypatch, **env):
    # The warm pool is off by default so create call counts stay exact.
    defaults = dict(SANDBOX_PROVIDER="cube", CUBE_TEMPLATE="tpl-test", CUBE_POOL_MIN_IDLE="0")
    return _reload_with_env(
        monkeypatch, "core.workspace.sandbox.providers.cube.provider", {**defaults, **env}
    )


def _install_fake_e2b(monkeypatch):
    """Inject fake e2b modules so cube_provider can import + run without the SDK."""

    class TimeoutException(Exception):
        pass

    class CommandExitException(Exception):
        def __init__(self, stdout="", stderr="", exit_code=1):
            super().__init__(f"exit {exit_code}")
            self.stdout, self.stderr, self.exit_code = stdout, stderr, exit_code

    AsyncSandbox = MagicMock(name="AsyncSandbox")
    eci = types.ModuleType("e2b_code_interpreter")
    eci.AsyncSandbox = AsyncSandbox
    monkeypatch.setitem(sys.modules, "e2b_code_interpreter", eci)
    for n in ("e2b", "e2b.sandbox", "e2b.sandbox.commands"):
        monkeypatch.setitem(sys.modules, n, types.ModuleType(n))
    exc = types.ModuleType("e2b.exceptions")
    exc.TimeoutException = TimeoutException
    monkeypatch.setitem(sys.modules, "e2b.exceptions", exc)
    ch = types.ModuleType("e2b.sandbox.commands.command_handle")
    ch.CommandExitException = CommandExitException
    monkeypatch.setitem(sys.modules, "e2b.sandbox.commands.command_handle", ch)
    return AsyncSandbox, TimeoutException, CommandExitException


def _fake_sbx(sandbox_id="sbx-1", stdout="ok\n", stderr="", exit_code=0, run_exc=None):
    sbx = MagicMock(name="sandbox")
    sbx.sandbox_id = sandbox_id
    sbx.set_timeout = AsyncMock()

    async def run(command, **kwargs):
        if kwargs.get("background"):
            if run_exc is not None and not hasattr(run_exc, "exit_code"):
                raise run_exc
            kwargs["on_stdout"](getattr(run_exc, "stdout", stdout))
            kwargs["on_stderr"](getattr(run_exc, "stderr", stderr))
            return SimpleNamespace(
                wait=(
                    AsyncMock(side_effect=run_exc)
                    if run_exc
                    else AsyncMock(return_value=SimpleNamespace(exit_code=exit_code))
                ),
                kill=AsyncMock(),
            )
        return SimpleNamespace(stdout=stdout, stderr=stderr, exit_code=exit_code)

    sbx.commands.run = AsyncMock(side_effect=run)
    sbx.files.write = AsyncMock()
    sbx.files.read = AsyncMock(return_value=b"")
    sbx.kill = AsyncMock()
    return sbx


def _bash_req(**over):
    from core.workspace.sandbox import ProcessRequest

    kw = dict(
        script_content="echo hi",
        script_name="_bash.sh",
        language="bash",
        timeout=30,
        session_id="cube-test",
    )
    kw.update(over)
    return ProcessRequest(**kw)


def _fake_listed(sandbox_id, owner):
    return SimpleNamespace(
        sandbox_id=sandbox_id, metadata={"hugagent-owner": owner}, state="running"
    )


def _fake_paginator(items):
    p = MagicMock(name="paginator")
    p.next_items = AsyncMock(return_value=items)
    p.has_next = False
    return p


def controller_config():
    """A connection to a controller nobody listens on, with the key sandbox tokens derive from."""
    from opensandbox.config import ConnectionConfig

    return ConnectionConfig(domain="http://controller:8080", api_key="k" * 64)


def fake_sandbox_manager():
    """``SandboxManager`` whose controller knows no metadata for any sandbox."""
    manager = SimpleNamespace(
        get_sandbox_info=AsyncMock(return_value=SimpleNamespace(metadata={})), close=AsyncMock()
    )
    return SimpleNamespace(create=AsyncMock(return_value=manager))


def patch_open_settings(monkeypatch, value):
    """Isolate the configuration of the concrete OpenSandbox components under test."""
    for name in ("creation", "lifecycle", "snapshots", "tracking", "reclamation"):
        module = importlib.import_module(
            "core.workspace.sandbox.providers.opensandbox.instances." + name
        )
        if hasattr(module, "settings"):
            monkeypatch.setattr(module, "settings", value)
    for owner in ("dingtalk", "lark", "email", "yida"):
        module = importlib.import_module(f"integrations.{owner}.mounts")
        monkeypatch.setattr(module, "settings", value)


def install_session_scope(provider):
    @asynccontextmanager
    async def use(session_id, user_id=None):
        yield await provider._get_or_create_session(session_id, user_id=user_id)

    provider._session_use = use
