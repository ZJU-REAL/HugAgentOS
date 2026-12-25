"""Every real sandbox provider satisfies its contract on its own.

The providers do not subclass the Protocols in ``core.sandbox.protocol``: a member the
Protocol declares but a provider forgets fails only at the first call site that reads it,
in production, and call-site tests hand in fakes that hide the gap (the agent API
``runs_on_host`` AttributeError on ``TeamOpenSandboxProvider``). Add new providers here.
"""

import importlib
import importlib.util

import pytest

from core.sandbox.protocol import OrdinarySandboxProvider, SandboxProvider

# What ``SANDBOX_PROVIDER`` can select; these also serve the security console's admin view.
ORDINARY = [
    ("core.sandbox.providers.opensandbox.provider", "OpenSandboxProvider"),
    ("core.sandbox.providers.script_runner.provider", "ScriptRunnerProvider"),
    # The edition seam: the EE TeamOpenSandboxProvider or the CE overlay class.
    ("core.sandbox.providers.edition", "PersistentSandboxProvider"),
]
if importlib.util.find_spec("core.sandbox.providers.cube"):  # not shipped in CE
    ORDINARY.append(("core.sandbox.providers.cube.provider", "CubeSandboxProvider"))
SPECIAL = [
    ("features.evaluation.sandbox_provider.provider", "EvaluationSandboxProvider"),
    ("personal_agent.computer.sandbox", "PersonalSandboxProvider"),
]


def _members(protocol) -> set[str]:
    own = set()
    for klass in protocol.__mro__:
        if klass is object or klass.__name__ in {"Protocol", "Generic"}:
            continue
        own |= {n for n in getattr(klass, "__annotations__", {}) if not n.startswith("_")}
        own |= {n for n, v in vars(klass).items() if callable(v) and not n.startswith("_")}
    return own


@pytest.mark.parametrize(
    "module,name,contract",
    [(*item, OrdinarySandboxProvider) for item in ORDINARY]
    + [(*item, SandboxProvider) for item in SPECIAL],
)
def test_provider_declares_its_whole_contract(module, name, contract):
    cls = getattr(importlib.import_module(module), name)
    assert sorted(m for m in _members(contract) if not hasattr(cls, m)) == []
    # Whether a command runs without a container boundary is declared by the
    # provider, never inferred from a fallback at the call site.
    assert isinstance(cls.runs_on_host, bool)


def test_agent_api_accepts_the_real_persistent_provider(monkeypatch):
    # The production path that raised AttributeError: the agent API sandbox
    # gate reads runs_on_host through the router on the real provider the
    # factory builds for SANDBOX_PROVIDER=opensandbox (EE: TeamOpenSandboxProvider).
    import core.sandbox as sandbox
    from core.llm.api_runtime import agent_tools
    from core.sandbox.providers.edition import PersistentSandboxProvider
    from core.sandbox.sessions.router import SessionSandboxRouter

    router = SessionSandboxRouter(object.__new__(PersistentSandboxProvider))
    monkeypatch.setattr(sandbox, "get_sandbox_provider", lambda: router)
    monkeypatch.setenv("SANDBOX_TOOLS_ENABLED", "true")
    assert agent_tools._provider() is router
