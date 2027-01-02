"""A profile agent's load_plugin holder reaches the factory."""

from types import SimpleNamespace

from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.prompts import system
from core.agent.assembly.prompts.draft import PromptDraft
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.tools.assembled import AssembledTools
from core.foundation.harness.execution_manifest import PromptManifestBuilder


async def test_profile_hands_its_holder_to_the_factory(monkeypatch):
    async def prompt(request):
        return "profile prompt"

    profile = SimpleNamespace(system_prompt=prompt)
    monkeypatch.setattr("core.foundation.harness.registry.agent_profile", lambda name: profile)
    request, tools = AgentRequest(profile="personal_agent"), AssembledTools()

    async def assemble():
        draft = PromptDraft(PromptManifestBuilder())
        await system.write_system_prompt(
            request, AssemblyScope(), CapabilitySelection(), tools, draft, kb_catalog=""
        )
        return tools.plugin_runtime, draft.text

    assert await assemble() == (None, "profile prompt")  # no holder, no load_plugin
    tools.native.plugin_runtime = object()
    assert (await assemble())[0] is tools.native.plugin_runtime
