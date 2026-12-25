"""A profile agent's load_plugin holder reaches the factory."""

import inspect
from types import SimpleNamespace

from core.llm.factory.prompts import system
from core.llm.factory.tools.definitions import ToolAssembly


async def test_profile_hands_its_holder_to_the_factory(monkeypatch):
    async def prompt(request):
        return "profile prompt"

    profile = SimpleNamespace(system_prompt=prompt)
    monkeypatch.setattr("core.harness.registry.agent_profile", lambda name: profile)
    request, toolkit = SimpleNamespace(profile="personal_agent"), ToolAssembly()
    parameters = [name for name in inspect.signature(system.system_prompt).parameters][1:]

    async def assemble():
        kwargs = {**dict.fromkeys(parameters), "toolkit": toolkit}
        return (await system.system_prompt(request, **kwargs))[2:]

    assert await assemble() == (None, "profile prompt")  # no holder, no load_plugin
    toolkit.plugin_runtime = {"toolkit": None}
    assert (await assemble())[0] is toolkit.plugin_runtime
