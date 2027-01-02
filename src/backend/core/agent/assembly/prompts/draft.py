"""The system prompt under construction, together with the manifest that accounts for it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.request import AgentRequest
from core.foundation.harness.execution_manifest import PromptManifestBuilder


@dataclass
class PromptDraft:
    """Every section goes through here, so the text and its manifest never disagree."""

    manifest: PromptManifestBuilder
    text: str = ""

    @classmethod
    def begin(cls, request: AgentRequest, selection: CapabilitySelection) -> PromptDraft:
        """Open the draft on what the run is about.

        The execution manifest is assembled alongside the real prompt/tool
        request. It hashes complete inputs but only persists hashes and public
        references. Binding happens after the final prompt and tool schemas exist,
        still before the Agent can execute anything.
        """
        profile = selection.profile
        return cls(
            PromptManifestBuilder(
                context={
                    "workspace_id": str(request.workspace_id or "default"),
                    "project_id": str((request.project_ctx or {}).get("project_id") or ""),
                    "project": dict(request.project_ctx or {}),
                    "chat_mode": str(request.chat_mode or "default"),
                    "model": {
                        "name": str(request.model_name or ""),
                        "provider_id": str(request.model_provider_id or ""),
                    },
                    "capabilities": {
                        "skill_ids": list(selection.bound_skill_ids),
                        "mcp_ids": list(request.enabled_mcp_ids or []),
                        "kb_ids": list(request.enabled_kb_ids or []),
                    },
                    "orchestration_profile_id": str(profile.profile_id),
                    "workflow_policy_version": str(profile.version),
                    "prompt_fragment_ids": list(profile.prompt_fragments or []),
                }
            )
        )

    def open_with(self, section_id: str, content: str, **meta: Any) -> None:
        """Make ``content`` the base of the prompt."""
        self.manifest.add_prompt_section(section_id, content, **meta)
        self.text = content

    def append(self, section_id: str, content: str, *, sep: str = "\n\n", **meta: Any) -> None:
        """Add a section; an empty one leaves no trace."""
        if content:
            self.manifest.add_prompt_section(section_id, content, **meta)
            self.text += sep + content
