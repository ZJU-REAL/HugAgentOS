"""Harness 4.8 canonical context contracts (no AgentScope dependency)."""
from __future__ import annotations

import json

import pytest
from core.agent.context.assembler import ContextAssembler
from core.foundation.infra.immutable import thaw_json
from core.models.constants import IMAGE_TOKEN_RESERVE
from tests.llm.context_test_support import context_item, tool_call_item, tool_result_item


def _system_item(item_id, text):
    return context_item(
        item_id, text, kind="system_rule", origin="platform:system", trust="platform",
        priority=1000, truncation_policy="never", created_seq=0, render_role="system",
    )


def test_assembly_preserves_context_order_regardless_of_sequence():
    items = [context_item("u2", "second", created_seq=20), _system_item("system", "critical rules"), context_item("u1", "first", created_seq=10)]
    left = ContextAssembler(total_budget=500).assemble(items)
    right = ContextAssembler(total_budget=500).assemble(list(reversed(items)))
    assert [i.item_id for i in left.included] == ["u2", "system", "u1"]
    assert [i.item_id for i in right.included] == ["u1", "system", "u2"]
    assert ContextAssembler(total_budget=500).assemble(items).manifest_hash == left.manifest_hash


def test_low_trust_content_cannot_displace_critical_system_item():
    system = _system_item("system", "S" * 80)
    untrusted = context_item("external", "E" * 400, kind="project_material", origin="external:file", trust="untrusted", priority=10, token_budget=200, truncation_policy="drop")
    assembly = ContextAssembler(total_budget=45).assemble([untrusted, system])
    assert [i.item_id for i in assembly.included] == ["system"]
    assert assembly.excluded[0].item_id == "external" and assembly.manifest["excluded"][0]["reason"] == "budget"


def test_item_budget_applies_explicit_head_tail_truncation_and_explains_it():
    long_memory = context_item("memory", "head-" + "x" * 400 + "-tail", kind="memory", origin="memory:l2", trust="memory", priority=700, token_budget=30)
    assembly = ContextAssembler(total_budget=100).assemble([long_memory])
    rendered = str(assembly.included[0].content)
    assert rendered.startswith("head-") and rendered.endswith("-tail") and "omitted" in rendered
    entry = assembly.manifest["included"][0]
    assert entry["action"] == "truncated" and entry["original_tokens"] > entry["final_tokens"]


def test_tool_call_and_result_are_kept_or_excluded_as_one_pair():
    pair = [tool_call_item("call:t1", "t1"), tool_result_item("result:t1", "t1", "R" * 600)]
    fits = ContextAssembler(total_budget=90).assemble(pair)
    assert {i.kind for i in fits.included} == {"tool_call", "tool_result"}
    assert fits.included[1].content["type"] == "tool_result" and "pruned" in fits.included[1].content["output"]
    assert fits.pruned_items == 1 and fits.manifest["included"][1]["action"] == "pruned"

    dropped = ContextAssembler(total_budget=1).assemble(pair)
    assert dropped.included == () and dropped.cut_units == 1
    assert {e["reason"] for e in dropped.manifest["excluded"]} == {"budget_cut"}

    # With room overall, a result over its own allowance is shortened, not dropped.
    pair[1] = tool_result_item("result:t1", "t1", "R" * 600, token_budget=60)
    cut = ContextAssembler(total_budget=1_000).assemble(pair)
    assert "omitted" in cut.included[1].content["output"]


@pytest.mark.parametrize(
    "items,budget",
    [
        ([context_item("result:orphan", {"type": "tool_result", "id": "orphan", "output": "no call"}, kind="tool_result", pair_id="orphan", render_role="assistant")], 100),
        (
            [
                tool_call_item("call:one", "same", created_seq=1),
                tool_result_item("result", "same", "done", created_seq=3),
                tool_call_item("call:two", "same", created_seq=2),
            ],
            1_000,
        ),
    ],
    ids=["orphan-tool-result", "duplicate-tool-call-multiplicity"],
)
def test_malformed_tool_pairs_are_excluded(items, budget):
    assembly = ContextAssembler(total_budget=budget).assemble(items)
    assert assembly.included == ()
    assert {e["reason"] for e in assembly.manifest["excluded"]} == {"malformed_tool_pair"}


def test_duplicate_item_ids_are_rejected_before_manifest_records_can_alias():
    with pytest.raises(ValueError, match="item_id values must be unique"):
        ContextAssembler(total_budget=100).assemble([context_item("duplicate", "A", created_seq=1), context_item("duplicate", "B", created_seq=2)])


def test_data_block_is_dropped_whole_instead_of_becoming_truncated_json_text():
    image = context_item(
        "image", {"type": "data", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 4_000}},
        kind="attachment", token_budget=2_000, truncation_policy="head_tail",
    )
    assembly = ContextAssembler(total_budget=1_000).assemble([image])
    assert image.truncation_policy == "drop" and assembly.included == ()
    assert assembly.manifest["excluded"][0]["reason"] == "budget"


def test_manifest_is_sanitized_and_content_hash_sensitive():
    first = ContextAssembler(total_budget=100).assemble([context_item("private", "do not persist this plaintext")])
    second = ContextAssembler(total_budget=100).assemble([context_item("private", "do not persist this plaintexT")])
    assert "do not persist" not in json.dumps(first.manifest, ensure_ascii=False)
    assert first.manifest_hash != second.manifest_hash


@pytest.mark.parametrize("policy", ["head_tail", "tail"])
@pytest.mark.parametrize("total_budget,text_budget,action", [(5_000, 200, "truncated"), (IMAGE_TOKEN_RESERVE + 176, 20_000, "pruned")])
def test_tool_text_budget_and_history_pruning_preserve_image_blocks(policy, total_budget, text_budget, action):
    image = {"type": "data", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 160_000}}
    call = tool_call_item("image-call", "image", created_seq=1)
    result = tool_result_item(
        "image-result", "image", [{"type": "text", "text": '"\n截图' * 2_000}, image],
        created_seq=2, token_budget=text_budget, truncation_policy=policy,
    )
    assembly = ContextAssembler(total_budget=total_budget).assemble([call, result])
    retained = next(i for i in assembly.included if i.kind == "tool_result")
    output = thaw_json(retained.content)["output"]
    assert output[1:] == [image] and output[0]["type"] == "text" and output[0]["text"]
    if action == "pruned" or policy == "head_tail":
        assert "omitted" in output[0]["text"]
    record = next(row for row in assembly.manifest["included"] if row["item_id"] == "image-result")
    assert record["action"] == action and assembly.excluded == ()
