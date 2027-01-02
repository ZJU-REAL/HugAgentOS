"""Assembly stage: tell the agent where it runs and which policies govern this run."""

from __future__ import annotations

import asyncio
from datetime import datetime

from core.agent.assembly.prompts import policy
from core.agent.assembly.prompts.draft import PromptDraft
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.tools.assembled import AssembledTools
from core.evolution.profiles.agent_profile import AgentProfile
from core.foundation.config import local_mode
from prompts.desktop_workspace import build_environment_context, build_local_mode_guidance

_EVALUATION_GUIDANCE = (
    "This is a benchmark attempt in one leased OpenSandbox container. "
    "Native Bash, Read, Write, Edit, Glob, Grep and child agents share that container. "
    "Use the task's requested paths. Relative file paths use /workspace. "
    "Account files, credentials, history, memory and external connectors are unavailable. "
    "Leave outputs at the requested task paths for the verifier; do not publish artifacts."
)
_AGENT_API_GUIDANCE = (
    "当前是子智能体专属 API 会话，只能使用本智能体绑定的能力及当前会话产物。"
    "不提供账号的个人记忆、其他会话、个人空间或个人登录凭据。"
    "Bash 和文件沙箱操作需要独立容器；不可用时如实说明，不尝试主机命令或其他路径。"
    "生成文件后用 sandbox_get_artifact 登记，再用 pin_to_workspace 交付文件 ID。"
)


async def append_run_context(
    request: AgentRequest,
    scope: AssemblyScope,
    profile: AgentProfile,
    tools: AssembledTools,
    draft: PromptDraft,
) -> None:
    """Append the desktop environment, the profile's rules and the scope's limits to ``draft``."""
    if scope.for_account and local_mode.local_mode_enabled():
        _append_local_environment(request, tools, draft)

    # Prompt fragments of the active profile. Scoping a rule in prose was measured
    # not to work (the model ignores the exception or over-applies it), so a
    # fragment reaches only the task types its profile governs.
    if profile.prompt_fragments:
        fragments = await asyncio.to_thread(
            policy.resolve_prompt_fragments, profile.prompt_fragments
        )
        if fragments:
            draft.append(
                "runtime/evolved_fragments",
                policy.render_dynamic_block(fragments),
                origin="evolution:prompt_fragments",
                trust="governed_runtime",
                priority=920,
                cache_class="profile",
                version=str(profile.version),
                reference=f"profile:{profile.profile_id}",
                sensitive=True,
            )
            scope.log_step("%d profile prompt fragment(s) appended", len(fragments))

    limits = dict(trust="platform", priority=980, cache_class="capability_set", version="1")
    if scope.evaluation is not None:
        draft.append(
            "runtime/evaluation", _EVALUATION_GUIDANCE, origin="builtin:evaluation", **limits
        )
    if scope.api is not None:
        draft.append("runtime/agent_api", _AGENT_API_GUIDANCE, origin="builtin:agent_api", **limits)


def _append_local_environment(
    request: AgentRequest, tools: AssembledTools, draft: PromptDraft
) -> None:
    """Describe the user's own machine, unless the base prompt already did."""
    if any(
        section.id in {"runtime/environment", "runtime/local_mode"}
        for section, _ in draft.manifest.prompt_section_sources()
    ):
        return
    environment = build_environment_context(
        {
            **(request.project_ctx or {}),
            "chat_id": request.chat_id,
            "sandbox_session_id": tools.sandbox_session,
            "approval_mode": request.approval_mode,
        },
        current_date=datetime.now().strftime("%Y-%m-%d"),
    )
    for section_id, content in (
        ("runtime/environment", environment),
        ("runtime/local_mode", build_local_mode_guidance()),
    ):
        draft.append(
            section_id,
            content,
            origin="builtin:local_mode",
            trust="platform",
            priority=950,
            cache_class="workspace",
            version="1",
            sensitive=True,
        )
