"""Bind what a run sends to the model — prompt, tools, asset versions — to its evidence."""

from __future__ import annotations

import asyncio
from typing import Any

from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import logger
from core.agent.loop.compacting_agent import bind_prompt_surface
from core.evolution import runtime_binding
from core.foundation.harness.execution_manifest import (
    PromptManifestBuilder,
    tool_manifest_from_schemas,
)
from core.foundation.infra.failures import record_best_effort_failure


class RunEvidence:
    """Keeps the agent's execution manifest and asset bundle on the surface it really uses.

    A run starts on one surface (system prompt, tools, skills) and ``load_plugin``
    may change it. Failing to record evidence never fails the turn.
    """

    def __init__(
        self,
        request: AgentRequest,
        selection: CapabilitySelection,
        prompt_manifest: PromptManifestBuilder,
        system_prompt: str,
        native_tool_names: set[str],
    ) -> None:
        self._request = request
        self._profile = selection.profile
        self._skill_ids = selection.bound_skill_ids
        self._skill_evidence = selection.skill_evidence
        self._prompt_manifest = prompt_manifest
        self.system_prompt = system_prompt
        self._native_tool_names = native_tool_names

    def _manifest_for(self, surface: Any) -> Any:
        """Build one manifest generation from a toolkit-owned snapshot."""
        builder = self._prompt_manifest.fork()
        tool_manifest_from_schemas(
            builder, surface.tool_schemas, builtin_tool_names=self._native_tool_names
        )
        prompt = self.system_prompt
        if surface.skill_instructions:
            prompt += "\n" + surface.skill_instructions
            builder.add_prompt_section(
                "runtime/agent_skills",
                surface.skill_instructions,
                origin="agentscope:skill_registry",
                trust="configured_service",
                priority=1000,
                cache_class="capability_set",
                version="1",
                sensitive=True,
            )
        return builder.build(final_prompt=prompt, surface_generation=surface.generation)

    def _bind(self, manifest: Any) -> Any:
        """Resolve the versions of the bound assets (reads the database)."""
        request = self._request
        return runtime_binding.bind_runtime_assets(
            run_id=request.run_id,
            capability_scope=request.capability_scope,
            skill_ids=self._skill_ids,
            kb_ids=request.enabled_kb_ids,
            model_name=request.model_name,
            model_provider_id=request.model_provider_id,
            chat_mode=request.chat_mode,
            memory_enabled=request.memory_enabled,
            workspace_id=str(request.workspace_id or "default"),
            orchestration_profile_id=self._profile.profile_id,
            workflow_policy_version=self._profile.version,
            execution_manifest=manifest,
            manifest_required=True,
        )

    async def attach(self, agent: Any, tool_schemas: list[dict[str, Any]]) -> None:
        """Bind the agent's first surface and follow its later ones.

        The manifest is built from the exact same frozen surface AgentScope will use
        for its first model request: late tools (call_subagent/update_plan/load_plugin)
        are already registered. Compaction accounting reads the same surface instead
        of re-querying MCPs on the pre-turn latency path.
        """
        manifest = None
        agent._jx_compaction_system_prompt = self.system_prompt
        agent._jx_compaction_tool_schemas = tool_schemas
        try:
            surface = await agent.toolkit.freeze_execution_surface()
            bind_prompt_surface(agent, self.system_prompt, surface)
            manifest = self._manifest_for(surface)
            logger.info(
                "[manifest] generation=%s aggregate=%s prompt=%s tools=%s context=%s",
                manifest.surface_generation,
                manifest.aggregate_hash,
                manifest.prompt_hash,
                manifest.tool_manifest_hash,
                manifest.context_hash,
            )
        except Exception as exc:  # pragma: no cover - evidence must not fail a turn
            logger.warning("[manifest] final manifest unavailable: %s", exc)

        bundle = None
        try:
            bundle = await asyncio.to_thread(self._bind, manifest)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("[binder] binding skipped: %s", exc)
        # Carry the frozen bundle on the agent so the post-response evidence
        # assembler can record what this run actually used without re-resolving it
        # (by then the versions may already have moved).
        agent.bind_execution_surface(manifest, bundle=bundle)
        if self._skill_evidence is not None:
            agent._jx_skill_selection = self._skill_evidence

        async def on_request(request_manifest: Any) -> None:
            self._publish_request(agent, request_manifest)

        async def on_surface(surface: Any) -> None:
            await self._publish_surface(agent, surface)

        agent.set_context_manifest_listener(on_request)
        agent.toolkit.set_execution_surface_listener(on_surface)

    def _publish_request(self, agent: Any, manifest: Any) -> None:
        """Bind the exact post-budget context manifest used for this request."""
        try:
            bundle = runtime_binding.rebind_execution_manifest(
                base_bundle=getattr(agent, "_jx_asset_bundle", None),
                execution_manifest=manifest,
            )
            agent.bind_request_evidence(manifest, bundle=bundle)
            logger.info(
                "[manifest] request aggregate=%s context_manifest=%s",
                manifest.aggregate_hash,
                manifest.context_manifest_hash,
            )
        except Exception as exc:  # evidence refresh must not fail the turn
            logger.warning("[manifest] request context binding unavailable: %s", exc)
            # Keep the in-memory request manifest even if durable evidence is
            # unavailable, but remove the stale base bundle. Episode assembly
            # treats a missing bundle as partial instead of falsely persisting
            # the pre-context surface as complete request evidence.
            agent.clear_request_evidence(manifest)

    async def _publish_surface(self, agent: Any, surface: Any) -> None:
        """Refresh run evidence before AgentScope consumes a changed surface."""
        # Progressive load_plugin changes the actual prompt/tool surface during
        # a run. Keep post-turn compaction on the latest generation even when
        # evidence binding itself is temporarily unavailable.
        bind_prompt_surface(agent, self.system_prompt, surface)
        try:
            manifest = self._manifest_for(surface)
            bundle = await asyncio.to_thread(self._bind, manifest)
            agent.bind_execution_surface(manifest, bundle=bundle)
            logger.info(
                "[manifest] generation=%s aggregate=%s",
                manifest.surface_generation,
                manifest.aggregate_hash,
            )
        except Exception as exc:  # evidence refresh must not fail the turn
            logger.warning("[manifest] surface generation refresh unavailable: %s", exc)
            try:
                agent.bind_execution_surface(None, bundle=await asyncio.to_thread(self._bind, None))
            except Exception as error:  # pragma: no cover - last-resort availability path
                record_best_effort_failure(
                    "core.agent.assembly.construction.run_evidence:_publish_surface", error
                )
