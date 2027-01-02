"""Every real sandbox provider satisfies its contract on its own.

The providers do not subclass the Protocols in ``core.workspace.sandbox.protocol``: a member the
Protocol declares but a provider forgets fails only at the first call site that reads it,
in production, and call-site tests hand in fakes that hide the gap (the agent API
``runs_on_host`` AttributeError on ``TeamOpenSandboxProvider``). Add new providers here.
"""

import importlib
import importlib.util

import pytest

from core.workspace.sandbox.protocol import OrdinarySandboxProvider, SandboxProvider

# What ``SANDBOX_PROVIDER`` can select; these also serve the security console's admin view.
ORDINARY = [
    ("core.workspace.sandbox.providers.opensandbox.provider", "OpenSandboxProvider"),
    ("core.workspace.sandbox.providers.script_runner", "ScriptRunnerProvider"),
    # The edition seam: the EE TeamOpenSandboxProvider or the CE overlay class.
    ("core.workspace.sandbox.providers.edition", "PersistentSandboxProvider"),
]
if importlib.util.find_spec("core.workspace.sandbox.providers.cube"):  # not shipped in CE
    ORDINARY.append(("core.workspace.sandbox.providers.cube.provider", "CubeSandboxProvider"))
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
    import core.workspace.sandbox as sandbox
    from core.agent.api_access import tools as agent_tools
    from core.workspace.sandbox.providers.edition import PersistentSandboxProvider
    from core.workspace.sandbox.sessions.router import SessionSandboxRouter

    router = SessionSandboxRouter(object.__new__(PersistentSandboxProvider))
    monkeypatch.setattr(sandbox, "get_sandbox_provider", lambda: router)
    assert agent_tools.isolated_sandbox_provider() is router
