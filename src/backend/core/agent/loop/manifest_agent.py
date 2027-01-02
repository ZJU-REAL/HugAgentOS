"""AgentScope adapter that pins one execution surface per model request."""

from __future__ import annotations

import inspect
import logging
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from functools import cached_property
from typing import Any, AsyncIterator, Callable, Mapping, Optional

from agentscope.agent import Agent, InjectionConfig
from agentscope.message import ToolResultState
from agentscope.tool._response import ToolResponse
from core.agent.constants import INTERRUPTED_BY_META_KEY, INTERRUPTED_BY_STEER
from core.agent.context.messages.adapter import AgentScopeContextAdapter
from core.agent.context.assembler import ContextAssembler
from core.agent.context.content import estimate_context_tokens
from core.models.context_window import usable_context_window
from core.models.constants import FALLBACK_CONTEXT_WINDOW
from core.agent.context.budget.admission import enforce_context_budget
from core.models.chat.tool_schemas import derived

logger = logging.getLogger(__name__)

_TOOL_RESERVE_KEY = ("context_tool_reserve_tokens",)


# What preparing a request publishes about it on the agent.
_REQUEST_EVIDENCE = ("_jx_context_assembly", "_jx_execution_manifest")
_MISSING = object()


@asynccontextmanager
async def preview_request(agent: Any) -> AsyncIterator[None]:
    """Prepare a request of ``agent`` that it will not send itself.

    Its context, the evidence published for its last request and the evidence
    listener are the same afterwards, so its next request publishes its own.
    """
    context = list(agent.state.context)
    evidence = {name: getattr(agent, name, _MISSING) for name in _REQUEST_EVIDENCE}
    listener = getattr(agent, "_jx_context_manifest_listener", None)
    agent._jx_context_manifest_listener = None
    try:
        yield
    finally:
        agent.state.context = context
        agent._jx_context_manifest_listener = listener
        for name, value in evidence.items():
            if value is not _MISSING:
                setattr(agent, name, value)
            elif hasattr(agent, name):
                delattr(agent, name)


@dataclass
class _FittedRequest:
    """One request's context assembled for one context window."""

    assembly: Any
    # The rendered messages; ``None`` for the request's own window, whose
    # messages are the ones the model is already being called with.
    messages: Optional[list[Any]] = None


class ManifestBoundAgent(Agent):
    """Ensure AgentScope and the execution manifest consume one snapshot."""

    def __init__(
        self, *args, context_adapter_factory=None, **kwargs
    ) -> None:  # noqa: ANN002,ANN003
        kwargs.setdefault("injection_config", InjectionConfig(inject_runtime_state=False))
        super().__init__(*args, **kwargs)
        self._context_adapter_factory = context_adapter_factory or AgentScopeContextAdapter

    @property
    def context_adapter_factory(self):  # noqa: ANN201
        return self._context_adapter_factory

    @cached_property
    def _context_adapter(self) -> Any:
        """One adapter for every request of this agent, so it keeps its memo."""
        return self._context_adapter_factory()

    @cached_property
    def _fallback_context_adapter(self) -> Any:
        """The adapter that refits rendered requests to failover windows.

        Its input is the primary request's rendered messages, not the agent's
        state, so it keeps a memo of its own: sharing the primary adapter would
        replace that memo with these items after every failover switch.
        """
        return self._context_adapter_factory()

    def _reference_items(self, base_manifest: Any) -> list[Any]:
        """Prompt-side items of the bound surface, derived once per surface.

        ``bind_execution_surface`` replaces the manifest object whenever the
        surface changes, so the object itself is the key.
        """
        memo = getattr(self, "_jx_reference_items", None)
        if memo is None or memo[0] is not base_manifest:
            memo = (
                base_manifest,
                self._context_adapter.reference_items_from_execution_manifest(base_manifest),
            )
            self._jx_reference_items = memo
        return memo[1]

    async def _acting(self, tool_call):  # noqa: ANN001, ANN202
        """Let the run go on after a user steer stopped a tool.

        AgentScope ends the whole reply on an ``INTERRUPTED`` result, which is
        right for a cancelled run. A steer only replaces the tool call: the
        model must still reason over the new instruction, so the agent sees that
        result as a failed one. Hooks and the effect ledger, which run inside
        this call, and the event stream keep reporting it as interrupted.
        """
        async with aclosing(super()._acting(tool_call)) as stream:
            async for item in stream:
                if (
                    isinstance(item, ToolResponse)
                    and item.state == ToolResultState.INTERRUPTED
                    and (item.metadata or {}).get(INTERRUPTED_BY_META_KEY) == INTERRUPTED_BY_STEER
                ):
                    item = item.model_copy(update={"state": ToolResultState.ERROR})
                yield item

    async def compress_context(self, context_config=None, instructions=None) -> None:  # noqa: ANN001
        """Disable AgentScope's second, opaque context selector.

        Durable pre-turn compaction may replace history with an explicit
        checkpoint before it reaches the agent.  At request time the canonical
        assembler below is the sole budget authority and records every
        candidate decision.  Running AgentScope compression here would delete
        candidates before the final manifest and make exclusions unauditable.
        """
        del context_config, instructions

    @property
    def request_context_manifest(self) -> Mapping[str, Any]:
        """The latest request's context manifest, shared and read-only."""
        assembly = getattr(self, "_jx_context_assembly", None)
        return assembly.payload if assembly is not None else {}

    @property
    def execution_manifest(self) -> Any:
        return getattr(self, "_jx_execution_manifest", None)

    @property
    def evidence_bundle(self) -> Any:
        return getattr(self, "_jx_asset_bundle", None)

    def bind_execution_surface(self, manifest: Any, *, bundle: Any = None) -> None:
        """Publish one frozen surface through the agent's public evidence seam."""
        self._jx_base_execution_manifest = manifest
        self._jx_execution_manifest = manifest
        self._jx_asset_bundle = bundle

    def set_context_manifest_listener(
        self,
        listener: Optional[Callable[[Any], Any]],
    ) -> None:
        self._jx_context_manifest_listener = listener

    def bind_request_evidence(self, manifest: Any, *, bundle: Any) -> None:
        """Publish evidence for the exact post-budget model request."""
        self._jx_execution_manifest = manifest
        self._jx_asset_bundle = bundle

    def clear_request_evidence(self, manifest: Any) -> None:
        """Keep the manifest observable but fail closed on its unavailable bundle."""
        self._jx_execution_manifest = manifest
        self._jx_asset_bundle = None

    async def _publish_context_assembly(self, fitted: _FittedRequest, base_manifest: Any) -> None:
        """Publish one final assembly through the same evidence listener."""
        assembly = fitted.assembly
        self._jx_context_assembly = assembly
        await enforce_context_budget(self, assembly)
        if base_manifest is None:
            return
        request_manifest = base_manifest.with_context_manifest(assembly.document)
        self._jx_execution_manifest = request_manifest
        listener = getattr(self, "_jx_context_manifest_listener", None)
        if listener is not None:
            result = listener(request_manifest)
            if inspect.isawaitable(result):
                await result

    @staticmethod
    def _fit(items: list[Any], window: int, reserve: int) -> _FittedRequest:
        """Assemble *items* for one context window after the tool reserve."""
        budget = max(0, usable_context_window(window) - reserve)
        details = {
            "context_window": window,
            "tool_reserve_tokens": reserve,
            "message_budget": budget,
        }
        assembly = ContextAssembler(total_budget=budget, budget_details=details).assemble(items)
        return _FittedRequest(assembly=assembly)

    async def _prepare_candidate_context(self, candidate, messages, tools):
        """Fit the assembled request to the failover candidate about to be called.

        ``messages`` is what ``_prepare_model_input`` produced (model-call hooks
        observe it but cannot rewrite it). Each window is assembled once per
        request: the primary's window is the request's own assembly, and a
        fallback window is fitted from those messages on first use. Switching
        candidates republishes the evidence of the window actually called.
        """
        await enforce_context_budget(self)
        window = int(getattr(candidate, "context_size", 0) or FALLBACK_CONTEXT_WINDOW)
        fitted_by_window = getattr(self, "_jx_fitted_requests", None)
        if fitted_by_window is None:
            # Listener installed without a prepared request (direct callers).
            fitted_by_window = self._jx_fitted_requests = {}
        fitted = fitted_by_window.get(window)
        if fitted is None:
            adapter = self._fallback_context_adapter
            items = adapter.items_from_messages(messages, summary_text=self.state.summary)
            fitted = self._fit(items, window, self._tool_reserve_tokens(tools))
            fitted.messages = adapter.messages_from_items(fitted.assembly.included)
            fitted_by_window[window] = fitted
        if getattr(self, "_jx_context_assembly", None) is not fitted.assembly:
            base_manifest = getattr(self, "_jx_base_execution_manifest", None)
            await self._publish_context_assembly(fitted, base_manifest)
        return messages if fitted.messages is None else fitted.messages

    @staticmethod
    def _tool_reserve_tokens(tools: Any) -> int:
        """Token cost of the frozen tool schemas, measured once per surface generation.

        The estimate walks and re-serializes every schema — milliseconds per
        call on a large tool surface, and this runs on every model call in the
        ReAct loop. The toolkit hands every request of one generation the same
        ``FrozenToolSchemas`` value, so the measurement is remembered on it.
        """
        return derived(tools, _TOOL_RESERVE_KEY, lambda: estimate_context_tokens(tools))

    async def _prepare_model_input(self):  # noqa: ANN202
        await enforce_context_budget(self)
        freeze = getattr(self.toolkit, "freeze_execution_surface", None)
        if freeze is not None:
            # Publishes a changed surface (evidence, compaction) before use.
            await freeze(self.state.tool_context.activated_groups)
        model_input = await super()._prepare_model_input()

        adapter = self._context_adapter
        items = adapter.items_from_messages(
            model_input["messages"],
            summary_text=self.state.summary,
        )
        base_manifest = getattr(
            self,
            "_jx_base_execution_manifest",
            getattr(self, "_jx_execution_manifest", None),
        )
        if base_manifest is not None:
            # Prompt-side material (live project content) belongs to the prefix,
            # behind the system prompt and ahead of the conversation. The
            # assembler emits items in the order it receives them, so place them
            # here instead of appending and relying on a sort to hoist them back.
            references = self._reference_items(base_manifest)
            if references:
                head = 0
                while head < len(items) and items[head].render_role == "system":
                    head += 1
                items[head:head] = references

        # The usable share already carries the headroom for the response, so the
        # only thing subtracted here is the measured tool schema.
        window = int(getattr(self.model, "context_size", 0) or 0) or FALLBACK_CONTEXT_WINDOW
        fitted = self._fit(items, window, self._tool_reserve_tokens(model_input.get("tools")))
        assembly = fitted.assembly
        if assembly.cut_units or assembly.pruned_items:
            logger.info(
                "[context] history reduced to fit the request budget: "
                "cut_units=%d pruned_items=%d used=%d budget=%d",
                assembly.cut_units,
                assembly.pruned_items,
                assembly.used_tokens,
                assembly.total_budget,
            )
        model_input["messages"] = adapter.messages_from_items(assembly.included)
        self._jx_fitted_requests = {window: fitted}
        await self._publish_context_assembly(fitted, base_manifest)
        set_candidate_listener = getattr(self.model, "set_candidate_context_listener", None)
        if callable(set_candidate_listener):
            set_candidate_listener(self._prepare_candidate_context)
        return model_input


__all__ = ["ManifestBoundAgent"]
