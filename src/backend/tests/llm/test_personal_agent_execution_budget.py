"""Personal execution does not inherit chat turn budgets."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.construction.execution_budget import execution_budget
from core.agent.assembly.prompts.draft import PromptDraft
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.foundation.harness.registry import extension_points
from personal_agent.extension import register_profiles


@pytest.mark.parametrize("profile_name", ["personal_agent", "personal_agent_front", None])
def test_personal_turns_ignore_explicit_chat_budgets(profile_name, monkeypatch):
    monkeypatch.setattr(extension_points, "_tables", extension_points.ExtensionTables())
    register_profiles()
    monkeypatch.setenv("CHAT_MAIN_MAX_ITERS", "3")
    manifest = Mock()
    draft = PromptDraft(manifest, text="base")
    result = execution_budget(
        AgentRequest(profile=profile_name, max_iters=30),
        AssemblyScope(),
        CapabilitySelection(
            profile=SimpleNamespace(max_react_turns=6, version=1, profile_id="test")
        ),
        draft,
        SimpleNamespace(context_size=128000, model="test"),
    )
    if profile_name:
        assert result.max_iters == sys.maxsize
        assert draft.text == "base"
        manifest.add_prompt_section.assert_not_called()
    else:
        assert result.max_iters == 30
        manifest.add_prompt_section.assert_called_once()
