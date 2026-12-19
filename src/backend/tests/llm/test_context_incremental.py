"""Per-request context work is proportional to what changed, and still exact.

The agent translates its whole context into IR items, assembles and seals the
request manifest before every model call. These tests pin both halves of the
contract: an unchanged block is not re-derived (call counting, never timing),
and whatever is reused is indistinguishable from a fresh translation —
including when SDK objects are replaced or mutated in place.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from agentscope.message import Msg, TextBlock, ToolCallBlock, ToolResultBlock, UserMsg
from agentscope.model import ChatResponse

from core.evolution.cycle import runtime_binding as rb
from core.infra.immutable import thaw_json
from core.harness.execution_manifest import (
    CanonicalDocument,
    PromptManifestBuilder,
    canonical_json,
    stable_hash,
    stable_tool_schema_order,
)
from core.llm.context import compacting_agent as ca
from core.llm.context import items as items_module
from core.llm.constants import KIND_USER_INPUT
from core.llm.context.adapter import AgentScopeContextAdapter
from core.llm.context.content import content_key
from core.llm.context.ir import ContextAssembler
from core.llm.runtime.manifest_agent import ManifestBoundAgent
from core.llm.tools.ontology_toolkit import OntologyFilteredToolkit
from tests.llm.test_execution_surface_snapshot import CaptureModel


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
    assembly = ContextAssembler(total_budget=100_000, budget_details={"context_window": 9}).assemble(
        items
    )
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


def test_unchanged_blocks_are_not_rederived_and_new_ones_are(facts_calls):
    adapter = AgentScopeContextAdapter()
    context = _context(3)
    first, _ = _translate(adapter, context)
    assert len(facts_calls) == len(first)

    facts_calls.clear()
    context[-1].content.extend(_step(3))
    second, _ = _translate(adapter, context)

    assert len(facts_calls) == 3  # exactly the appended step
    # Untouched blocks yield the very same immutable item.
    assert all(a is b for a, b in zip(first[1:], second[1:]))


def test_reuse_is_indistinguishable_from_a_fresh_translation():
    adapter = AgentScopeContextAdapter()
    context = _context(4)
    _translate(adapter, context)
    context[-1].content.extend(_step(4))
    reused, reused_assembly = _translate(adapter, context)
    fresh, fresh_assembly = _translate(AgentScopeContextAdapter(), context)

    assert reused == fresh
    assert [item.content for item in reused] == [item.content for item in fresh]
    assert reused_assembly.manifest_hash == fresh_assembly.manifest_hash
    assert reused_assembly.manifest == fresh_assembly.manifest


def test_replaced_message_objects_do_not_defeat_or_corrupt_the_memo(facts_calls):
    adapter = AgentScopeContextAdapter()
    context = _context(3)
    _, before = _translate(adapter, context)
    facts_calls.clear()

    # A hook round-trip rebuilds every Msg and block from plain data.
    rebuilt = [Msg.model_validate(message.model_dump()) for message in context]
    _, after = _translate(adapter, rebuilt)

    assert facts_calls == []
    assert after.manifest_hash == before.manifest_hash


def test_in_place_mutation_of_a_block_is_seen():
    adapter = AgentScopeContextAdapter()
    context = _context(2)
    before, _ = _translate(adapter, context)
    result = context[-1].content[-1]
    result.output = "a different result"
    after, _ = _translate(adapter, context)
    fresh, _ = _translate(AgentScopeContextAdapter(), context)

    assert after[-1].content_hash != before[-1].content_hash
    assert after[-1] == fresh[-1]
    assert after[-1].content["output"] == "a different result"


def test_unchanged_items_render_from_their_source_blocks():
    adapter = AgentScopeContextAdapter()
    context = _context(2)
    items, assembly = _translate(adapter, context)
    rendered = adapter.messages_from_items(assembly.included)
    fresh = AgentScopeContextAdapter().messages_from_items(assembly.included)

    source_blocks = context[-1].content
    assert rendered[-1].content[0] is source_blocks[0]
    assert [block.model_dump(exclude={"id", "created_at"}) for block in rendered[-1].content] == [
        block.model_dump(exclude={"id", "created_at"}) for block in fresh[-1].content
    ]
    assert rendered[-1].metadata == fresh[-1].metadata


def test_a_truncated_item_is_rendered_from_its_new_content():
    adapter = AgentScopeContextAdapter()
    context = _context(1)
    context[-1].content[-1].output = "x" * 200_000
    items = adapter.items_from_messages(context)
    assembly = ContextAssembler(total_budget=100_000).assemble(items)
    rendered = adapter.messages_from_items(assembly.included)
    result = rendered[-1].content[-1]
    assert result is not context[-1].content[-1]
    assert len(result.output) < 200_000


# ── Content keys ─────────────────────────────────────────────────────────────


def test_content_key_separates_values_that_compare_equal_across_types():
    keys = {content_key(value) for value in (1, True, 1.0, "1", [1], {"1": 1}, (1,))}
    assert len(keys) == 6  # a tuple and a list normalize to the same JSON array
    assert content_key({1: "a"}) != content_key({True: "a"})
    assert content_key(0.0) != content_key(-0.0)


def test_content_key_refuses_leaves_that_may_render_differently():
    assert content_key({"amount": Decimal("1.0")}) is None
    assert content_key({"x": object()}) is None


def test_content_key_accepts_sdk_enum_state_and_tells_states_apart():
    from agentscope.message import ToolResultBlock

    running = ToolResultBlock(type="tool_result", id="c", name="read", output="r")
    done = running.model_copy(update={"state": "success"})
    assert content_key(running.model_dump()) is not None
    assert content_key(running.model_dump()) != content_key(done.model_dump())


def test_non_json_leaves_still_translate_without_the_memo():
    adapter = AgentScopeContextAdapter()
    from types import SimpleNamespace

    message = SimpleNamespace(
        role="user", name="user", metadata={}, content=[{"type": "custom", "value": Decimal("2.50")}]
    )
    first = adapter.items_from_messages([message])
    second = adapter.items_from_messages([message])
    assert first == second
    assert first[0] is not second[0]


# ── Sealed manifests ─────────────────────────────────────────────────────────


def test_assembly_document_is_byte_identical_to_canonical_json():
    adapter = AgentScopeContextAdapter()
    _, assembly = _translate(adapter, _context(3))
    manifest = assembly.manifest
    assert assembly.document.text == canonical_json(manifest)
    assert assembly.manifest_hash == stable_hash(manifest)
    assert assembly.budget_details == {"context_window": 9}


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
    from enum import Enum
    from pathlib import Path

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

    def items_from_messages(self, *args, **kwargs):  # noqa: ANN002,ANN003
        self.translations += 1
        return super().items_from_messages(*args, **kwargs)

    def reference_items_from_execution_manifest(self, manifest):  # noqa: ANN001,ANN201
        self.reference_derivations += 1
        return super().reference_items_from_execution_manifest(manifest)


def _bound_agent(model) -> ManifestBoundAgent:  # noqa: ANN001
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
async def test_agent_keeps_one_adapter_and_derives_references_once_per_surface():
    agent = _bound_agent(CaptureModel())
    agent.state.context = _context(2)
    await agent._prepare_model_input()
    agent.state.context[-1].content.extend(_step(2))
    await agent._prepare_model_input()

    adapter = agent._context_adapter
    assert adapter.translations == 2
    assert adapter.reference_derivations == 1


@pytest.mark.asyncio
async def test_failover_primary_reuses_the_assembled_request():
    from core.models import failover
    from tests.llm.test_model_failover import _build, _Candidate

    failover.clear_cooldowns()
    primary = _Candidate("primary", ("value", ChatResponse(content=[], is_last=True)), stream=False)
    backup = _Candidate("backup", ("value", ChatResponse(content=[], is_last=True)), stream=False)
    agent = _bound_agent(_build(primary, backup))
    published = []
    agent.set_context_manifest_listener(published.append)

    await agent.reply(UserMsg(name="user", content="hello"))

    assert primary.calls == 1
    assert agent._context_adapter.translations == 1
    assert len(published) == 1
    failover.clear_cooldowns()


@pytest.mark.asyncio
async def test_failover_candidate_with_another_window_is_reassembled_once():
    agent = _bound_agent(CaptureModel())
    published = []
    agent.set_context_manifest_listener(published.append)
    agent.state.context = _context(1)
    model_input = await agent._prepare_model_input()
    messages, tools = model_input["messages"], model_input["tools"]
    primary = agent._jx_context_assembly
    window = agent._jx_context_assembly.budget_details["context_window"]
    reserve = agent._jx_context_assembly.budget_details["tool_reserve_tokens"]
    adapter = agent._context_adapter
    assert adapter.translations == 1 and len(published) == 1

    def candidate(size):  # noqa: ANN001, ANN202
        return type("Candidate", (), {"context_size": size})()

    # The primary's window: the request as assembled, nothing redone.
    assert await agent._prepare_candidate_context(candidate(window), messages, tools) is messages
    assert adapter.translations == 1 and len(published) == 1

    # A narrower fallback is fitted once, with the same measured tool reserve,
    # by the fallback adapter: the primary adapter's memo is left alone.
    fallback = agent._fallback_context_adapter
    narrow = await agent._prepare_candidate_context(candidate(window // 2), messages, tools)
    assert (adapter.translations, fallback.translations) == (1, 1) and len(published) == 2
    assert agent._jx_context_assembly.budget_details == {
        "context_window": window // 2,
        "tool_reserve_tokens": reserve,
        "message_budget": agent._jx_context_assembly.total_budget,
    }
    assert agent.request_context_manifest["budget_details"]["context_window"] == window // 2
    # A second fallback of that width (or a retry) reuses it.
    assert await agent._prepare_candidate_context(candidate(window // 2), messages, tools) is narrow
    assert (adapter.translations, fallback.translations) == (1, 1) and len(published) == 2

    # Back on the primary's window, its own evidence is published again.
    assert await agent._prepare_candidate_context(candidate(window), messages, tools) is messages
    assert agent._jx_context_assembly is primary
    assert agent._jx_context_assembly.budget_details["context_window"] == window
    assert (adapter.translations, fallback.translations) == (1, 1) and len(published) == 3
    assert published[-1].context_manifest_hash == primary.manifest_hash

    # The next request of the same context still hits the primary memo: every
    # history item is the very object the first request built (the promoted
    # user instruction is re-marked per request by design).
    await agent._prepare_model_input()
    assert adapter.translations == 2
    pairs = list(zip(agent._jx_context_assembly.included, primary.included, strict=True))
    assert all(again is first for again, first in pairs if first.kind != KIND_USER_INPUT)


@pytest.mark.asyncio
async def test_failover_to_a_narrower_window_then_back_matches_a_fresh_fit():
    from core.models import failover
    from tests.llm.test_model_failover import _build, _Candidate, _status

    failover.clear_cooldowns()
    primary = _Candidate("wide", ("raise", _status(402)), stream=False)
    narrow = _Candidate("narrow", ("raise", _status(402)), stream=False)
    narrow.context_size = 8000
    narrow_twin = _Candidate("narrow-twin", ("value", ChatResponse(content=[], is_last=True)))
    narrow_twin.stream = False
    narrow_twin.context_size = 8000
    agent = _bound_agent(_build(primary, narrow, narrow_twin))
    published = []
    agent.set_context_manifest_listener(published.append)
    try:
        await agent.reply(UserMsg(name="user", content="hello"))
    finally:
        failover.clear_cooldowns()

    assert (primary.calls, narrow.calls, narrow_twin.calls) == (1, 1, 1)
    # Primary request, then one fit for the 8000 window shared by both fallbacks.
    assert agent._context_adapter.translations == 1
    assert agent._fallback_context_adapter.translations == 1
    assert [m.context_document.view["budget_details"]["context_window"] for m in published] == [
        32000,
        8000,
    ]


# ── Compaction metering ──────────────────────────────────────────────────────


def _compacting_agent(context, tool_schemas=None):  # noqa: ANN001
    from types import SimpleNamespace

    from agentscope.agent import ContextConfig

    from core.llm.runtime.state import AgentRuntimeState

    agent = object.__new__(ca.CompactingAgent)
    agent._jx_observation = None
    agent._jx_compacted_cursor = None
    agent._jx_trigger_ratio = 0.8
    agent.model = SimpleNamespace(context_size=1000)
    agent.context_config = ContextConfig()
    agent.state = AgentRuntimeState(context=list(context), summary="", chat_id="", session_id="s")
    agent._jx_compaction_system_prompt = "system"
    agent._jx_compaction_tool_schemas = tool_schemas
    return agent


def test_history_cursor_hashes_only_new_blocks(monkeypatch):
    agent = _compacting_agent(_context(2))
    hashed = []
    real = ca.stable_hash

    def counting(value):
        hashed.append(value)
        return real(value)

    monkeypatch.setattr(ca, "stable_hash", counting)
    first = agent._current_cursor()
    assert len(hashed) == 7
    hashed.clear()
    agent.state.context[-1].content.extend(_step(2))
    second = agent._current_cursor()

    assert len(hashed) == 3
    assert second[0] == first[0]
    assert second[1].blocks[:6] == first[1].blocks


def test_tool_schema_tokens_are_measured_once_per_surface_generation(monkeypatch):
    from core.llm.context import budget
    from core.models.tool_schemas import FrozenToolSchemas

    schema = {"type": "function", "function": {"name": "t", "parameters": {}}}
    surface = FrozenToolSchemas([schema])
    measured = []
    real = budget._tool_schema_tokens

    def counting(value):  # noqa: ANN001, ANN202
        measured.append(value)
        return real(value)

    monkeypatch.setattr(budget, "_tool_schema_tokens", counting)
    agent = _compacting_agent(_context(1), tool_schemas=surface)
    first = agent._estimate_prompt_tokens()
    assert agent._estimate_prompt_tokens() == first
    assert budget.estimate_context_budget(system_prompt="system", tool_schema=surface)
    assert len(measured) == 1

    # A new generation is a new value; a plain list is never remembered.
    agent._jx_compaction_tool_schemas = FrozenToolSchemas([schema])
    agent._estimate_prompt_tokens()
    budget.estimate_tool_schema_tokens([schema])
    budget.estimate_tool_schema_tokens([schema])
    assert len(measured) == 4
    assert first == budget.estimate_context_budget(
        system_prompt="system", tool_schema=[schema], messages=agent._history_for_summary()
    )["total_estimated_tokens"]


@pytest.mark.asyncio
async def test_compaction_surface_writers_hand_estimators_the_shared_generation(monkeypatch):
    from types import SimpleNamespace

    from core.agent_runtime.budget import _compaction_budget_inputs
    from core.llm.context import budget
    from core.llm.factory.runtime.evidence import cache_compaction_execution_surface
    from core.llm.factory.runtime.manifest_binding import manifest_binding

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
    builder = PromptManifestBuilder(context={"workspace_id": "ws"})
    _, _, initial_schemas, _, _ = await manifest_binding(
        SimpleNamespace(run_id="r"), _builtin_tool_names=set(), _log=SimpleNamespace(
            info=lambda *a: None, warning=lambda *a: None
        ), _manifest_builder=builder, profile=None, skill_ids_for_bindings=[],
        system_prompt="base", tool_schemas=[], toolkit=toolkit,
    )
    assert initial_schemas is surface.model_tool_schemas

    # Mid-turn trigger and pre-turn estimators: one serialization per generation.
    for _ in range(3):
        inputs = _compaction_budget_inputs(agent, 32_000)
        budget.estimate_context_budget(
            system_prompt=inputs["system_prompt"], tool_schema=inputs["tool_schema"]
        )
    assert len(measured) == 1


@pytest.mark.asyncio
async def test_request_tool_reserve_is_measured_once_per_surface(monkeypatch):
    from core.llm.runtime import manifest_agent

    measured = []
    real = manifest_agent.estimate_context_tokens

    def counting(value):  # noqa: ANN001, ANN202
        measured.append(value)
        return real(value)

    monkeypatch.setattr(manifest_agent, "estimate_context_tokens", counting)
    agent = _bound_agent(CaptureModel())
    agent.state.context = _context(1)
    first = await agent._prepare_model_input()
    second = await agent._prepare_model_input()
    assert first["tools"] is second["tools"]
    assert len(measured) == 1
