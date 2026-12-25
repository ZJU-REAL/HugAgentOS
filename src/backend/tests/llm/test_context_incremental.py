"""Per-request context work is proportional to what changed, and still exact.

The agent translates its whole context into IR items, assembles and seals the
request manifest before every model call. These tests pin both halves of the
contract: an unchanged block is not re-derived (call counting, never timing),
and whatever is reused is indistinguishable from a fresh translation —
including when SDK objects are replaced or mutated in place.
"""

import logging
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

import pytest
from agentscope.message import Msg, TextBlock, ToolCallBlock, ToolResultBlock
from core.agent_runtime.budget import _compaction_budget_inputs
from core.evolution.cycle import runtime_binding as rb
from core.harness.execution_manifest import (
    CanonicalDocument,
    PromptManifestBuilder,
    canonical_json,
    stable_tool_schema_order,
)
from core.infra.immutable import thaw_json
from core.llm.context import budget, compacting_agent
from core.llm.context import items as items_module
from core.llm.context.adapter import AgentScopeContextAdapter
from core.llm.context.content import content_key
from core.llm.context.ir import ContextAssembler
from core.llm.factory.runtime.evidence import cache_compaction_execution_surface
from core.llm.factory.runtime.manifest_binding import manifest_binding
from core.llm.runtime import manifest_agent
from core.llm.runtime.manifest_agent import ManifestBoundAgent
from core.llm.tools.ontology_toolkit import OntologyFilteredToolkit
from tests.llm.conftest import CaptureModel
from tests.llm.context_test_support import bare_compacting_agent


def _step(index: int, output: str = "result") -> list:
    return [
        TextBlock(type="text", text=f"thinking {index}"),
        ToolCallBlock(type="tool_call", id=f"call-{index}", name="read", input='{"p": 1}'),
        ToolResultBlock(type="tool_result", id=f"call-{index}", name="read", output=output),
    ]


def _context(steps: int) -> list[Msg]:
    blocks = [block for index in range(steps) for block in _step(index)]
    return [
        Msg(name="user", role="user", content=[TextBlock(type="text", text="question")]),
        Msg(name="agent", role="assistant", content=blocks),
    ]


def _translate(adapter: AgentScopeContextAdapter, messages: list[Msg]):
    items = adapter.items_from_messages(messages)
    assembly = ContextAssembler(
        total_budget=100_000, budget_details={"context_window": 9}
    ).assemble(items)
    return items, assembly


@pytest.fixture
def facts_calls(monkeypatch):
    calls = []
    original = items_module.ContentFacts.of.__func__

    def counting(cls, content):
        calls.append(content)
        return original(cls, content)

    monkeypatch.setattr(items_module.ContentFacts, "of", classmethod(counting))
    return calls


# ── Incremental translation ──────────────────────────────────────────────────


def test_unchanged_blocks_are_not_rederived_and_match_a_fresh_translation(facts_calls):
    adapter = AgentScopeContextAdapter()
    context = _context(3)
    first, _ = _translate(adapter, context)
    assert len(facts_calls) == len(first)

    facts_calls.clear()
    context[-1].content.extend(_step(3))
    second, reused_assembly = _translate(adapter, context)
    assert len(facts_calls) == 3  # exactly the appended step
    # Untouched blocks yield the very same immutable item.
    assert all(a is b for a, b in zip(first[1:], second[1:]))

    # A hook round-trip rebuilds every Msg and block from plain data: still a memo hit.
    facts_calls.clear()
    _translate(adapter, [Msg.model_validate(message.model_dump()) for message in context])
    assert facts_calls == []

    fresh, fresh_assembly = _translate(AgentScopeContextAdapter(), context)
    assert second == fresh
    assert reused_assembly.manifest == fresh_assembly.manifest


def test_in_place_mutation_of_a_block_is_seen():
    adapter = AgentScopeContextAdapter()
    context = _context(2)
    before, _ = _translate(adapter, context)
    context[-1].content[-1].output = "a different result"
    after, _ = _translate(adapter, context)
    fresh, _ = _translate(AgentScopeContextAdapter(), context)

    assert after[-1].content_hash != before[-1].content_hash
    assert after[-1] == fresh[-1]
    assert after[-1].content["output"] == "a different result"


# ── Content keys ─────────────────────────────────────────────────────────────


def test_content_key_separates_values_that_compare_equal_across_types():
    keys = {content_key(value) for value in (1, True, 1.0, "1", [1], {"1": 1}, (1,))}
    assert len(keys) == 6  # a tuple and a list normalize to the same JSON array
    assert content_key({1: "a"}) != content_key({True: "a"})
    assert content_key(0.0) != content_key(-0.0)
    # Leaves that may render differently get no key at all.
    assert content_key({"amount": Decimal("1.0")}) is None
    # SDK blocks carry enum states, which must be told apart.
    running = _step(0)[-1]
    done = running.model_copy(update={"state": "success"})
    assert None is not content_key(running.model_dump()) != content_key(done.model_dump())


def test_non_json_leaves_still_translate_without_the_memo():
    adapter = AgentScopeContextAdapter()
    message = SimpleNamespace(
        role="user",
        name="user",
        metadata={},
        content=[{"type": "custom", "value": Decimal("2.50")}],
    )
    first = adapter.items_from_messages([message])
    second = adapter.items_from_messages([message])
    assert first == second
    assert first[0] is not second[0]


# ── Sealed manifests ─────────────────────────────────────────────────────────


def test_request_manifest_reuses_the_assembly_digest_and_shares_evidence():
    builder = PromptManifestBuilder(context={"workspace_id": "ws"})
    builder.add_prompt_section(
        "system/base", "rules", origin="prompt:test", trust="platform", priority=1, cache_class="s"
    )
    base = builder.build(final_prompt="rules")
    _, assembly = _translate(AgentScopeContextAdapter(), _context(2))

    request = base.with_context_manifest(assembly.document)
    evidence = request.evidence()

    assert request.context_manifest_hash == assembly.manifest_hash
    assert evidence["context_manifest"] is assembly.document.view
    assert evidence["prompt_manifest"] is base.evidence()["prompt_manifest"]
    assert thaw_json(evidence) == request.to_dict()
    assert list(thaw_json(evidence)) == list(request.to_dict())
    with pytest.raises(TypeError):
        evidence["context_manifest"]["included"][0]["kind"] = "tampered"


def test_rebind_drops_the_superseded_request_bundle():
    rb.reset_for_tests()
    base = PromptManifestBuilder(context={}).build(final_prompt="p")
    base_bundle = rb.bind_runtime_assets(run_id="run-x", execution_manifest=base)
    first = rb.rebind_execution_manifest(
        run_id="run-x",
        base_bundle=base_bundle,
        execution_manifest=base.with_context_manifest(CanonicalDocument.of_json_data({"n": 1})),
    )
    second = rb.rebind_execution_manifest(
        run_id="run-x",
        base_bundle=first,
        execution_manifest=base.with_context_manifest(CanonicalDocument.of_json_data({"n": 2})),
    )
    assert rb.resolve_bundle_for_run("run-x") is second
    assert rb.get_bundle(first.bundle_id) is None
    assert second.to_dict()["execution_manifest"]["context_manifest"] == {"n": 2}
    rb.reset_for_tests()


def test_canonical_json_fast_paths_keep_the_generic_encoding():
    class Color(str, Enum):
        RED = "red"

    value = {
        2: [1, 2.5, True, None, ("t",)],
        "10": {"b": {"z", "a"}, "a": b"\x00"},
        "enum": Color.RED,
        "path": Path("/a/b"),
    }
    assert canonical_json(value) == (
        '{"10":{"a":{"bytes_sha256":"6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d",'
        '"length":1},"b":["a","z"]},"2":[1,2.5,true,null,["t"]],"enum":"red","path":"/a/b"}'
    )


def test_tool_schema_order_only_breaks_name_ties_by_content():
    def schema(name, marker):
        return {"type": "function", "function": {"name": name, "description": marker}}

    schemas = [schema("b", "2"), schema("a", "z"), schema("b", "1"), schema("a", "y")]
    expected = sorted(schemas, key=lambda s: (s["function"]["name"], canonical_json(s)))
    assert stable_tool_schema_order(schemas) == expected


# ── Agent request path ───────────────────────────────────────────────────────


class _CountingAdapter(AgentScopeContextAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.translations = 0
        self.reference_derivations = 0

    def items_from_messages(self, *args, **kwargs):
        self.translations += 1
        return super().items_from_messages(*args, **kwargs)

    def reference_items_from_execution_manifest(self, manifest):
        self.reference_derivations += 1
        return super().reference_items_from_execution_manifest(manifest)


def _bound_agent(model) -> ManifestBoundAgent:
    agent = ManifestBoundAgent(
        name="incremental",
        system_prompt="rules",
        model=model,
        toolkit=OntologyFilteredToolkit(),
        context_adapter_factory=_CountingAdapter,
    )
    builder = PromptManifestBuilder(context={"workspace_id": "ws"})
    builder.add_prompt_section(
        "system/base", "rules", origin="prompt:test", trust="platform", priority=1, cache_class="s"
    )
    agent.bind_execution_surface(builder.build(final_prompt="rules"))
    return agent


@pytest.mark.asyncio
async def test_agent_derives_references_and_tool_reserve_once_per_surface(monkeypatch):
    measured = []
    real = manifest_agent.estimate_context_tokens
    monkeypatch.setattr(
        manifest_agent, "estimate_context_tokens", lambda value: measured.append(1) or real(value)
    )
    agent = _bound_agent(CaptureModel())
    agent.state.context = _context(2)
    first = await agent._prepare_model_input()
    agent.state.context[-1].content.extend(_step(2))
    second = await agent._prepare_model_input()

    adapter = agent._context_adapter
    assert (adapter.translations, adapter.reference_derivations) == (2, 1)
    assert first["tools"] is second["tools"] and len(measured) == 1


@pytest.mark.asyncio
async def test_failover_candidate_with_another_window_is_reassembled_once():
    agent = _bound_agent(CaptureModel())
    published = []
    agent.set_context_manifest_listener(published.append)
    agent.state.context = _context(1)
    model_input = await agent._prepare_model_input()
    messages = model_input["messages"]
    primary = agent._jx_context_assembly
    window = primary.budget_details["context_window"]

    async def prepare(size):
        return await agent._prepare_candidate_context(
            SimpleNamespace(context_size=size), messages, model_input["tools"]
        )

    def translations():
        adapters = (agent._context_adapter, agent._fallback_context_adapter)
        return tuple(adapter.translations for adapter in adapters)

    # The primary's window: the request as assembled, nothing redone.
    assert await prepare(window) is messages
    assert translations() == (1, 0) and len(published) == 1

    # A narrower fallback is fitted once, with the same measured tool reserve, by the
    # fallback adapter; a second fallback of that width (or a retry) reuses it.
    narrow = await prepare(window // 2)
    assert translations() == (1, 1) and len(published) == 2
    fitted = agent._jx_context_assembly
    assert fitted.budget_details == {
        "context_window": window // 2,
        "tool_reserve_tokens": primary.budget_details["tool_reserve_tokens"],
        "message_budget": fitted.total_budget,
    }
    assert await prepare(window // 2) is narrow
    assert translations() == (1, 1) and len(published) == 2

    # Back on the primary's window, its own evidence is published again.
    assert await prepare(window) is messages
    assert agent._jx_context_assembly is primary
    assert translations() == (1, 1) and len(published) == 3
    assert published[-1].context_manifest_hash == primary.manifest_hash


# ── Compaction metering ──────────────────────────────────────────────────────


def test_history_cursor_hashes_only_new_blocks(monkeypatch):
    agent = bare_compacting_agent(_context(2))
    hashed = []
    real = compacting_agent.stable_hash
    monkeypatch.setattr(
        compacting_agent, "stable_hash", lambda value: hashed.append(value) or real(value)
    )
    first = agent._current_cursor()
    assert len(hashed) == 7
    hashed.clear()
    agent.state.context[-1].content.extend(_step(2))
    second = agent._current_cursor()
    assert len(hashed) == 3
    assert second[0] == first[0] and second[1].blocks[:6] == first[1].blocks


@pytest.mark.asyncio
async def test_compaction_surface_writers_hand_estimators_the_shared_generation(monkeypatch):
    measured = []
    real = budget._tool_schema_tokens
    monkeypatch.setattr(budget, "_tool_schema_tokens", lambda v: measured.append(v) or real(v))
    toolkit = OntologyFilteredToolkit()
    agent = SimpleNamespace(model=SimpleNamespace(model="m", resolved_model_provider_id="p"))
    toolkit.set_execution_surface_listener(
        lambda surface: cache_compaction_execution_surface(agent, "base", surface)
    )
    surface = await toolkit.freeze_execution_surface()
    assert agent._jx_compaction_tool_schemas is surface.model_tool_schemas

    # The assembly-time writer stores the same value.
    _, _, initial_schemas, _, _ = await manifest_binding(
        SimpleNamespace(run_id="r"),
        _builtin_tool_names=set(),
        _log=logging.getLogger(__name__),
        _manifest_builder=PromptManifestBuilder(context={"workspace_id": "ws"}),
        profile=None,
        skill_ids_for_bindings=[],
        system_prompt="base",
        tool_schemas=[],
        toolkit=toolkit,
    )
    assert initial_schemas is surface.model_tool_schemas

    # Mid-turn trigger and pre-turn estimators: one serialization per generation.
    for _ in range(3):
        inputs = _compaction_budget_inputs(agent, 32_000)
        budget.estimate_context_budget(
            system_prompt=inputs["system_prompt"], tool_schema=inputs["tool_schema"]
        )
    assert len(measured) == 1
