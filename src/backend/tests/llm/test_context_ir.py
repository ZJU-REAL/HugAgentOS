"""Harness 4.8 canonical context contracts (no AgentScope dependency)."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest
from core.infra.immutable import thaw_json
from core.llm.context.ir import ContextAssembler
from core.llm.context.items import ContextItem
from core.models.constants import IMAGE_TOKEN_RESERVE


def _item(
    item_id: str,
    content,
    *,
    kind: str = "user_input",
    origin: str = "user:chat",
    trust: str = "user",
    priority: int = 500,
    token_budget: int = 100,
    policy: str = "head_tail",
    created_seq: int = 1,
    role: str = "user",
    pair_id: str = "",
    visibility: str = "model",
):
    return ContextItem.create(
        item_id=item_id, kind=kind, origin=origin, trust=trust, visibility=visibility,
        priority=priority, token_budget=token_budget, truncation_policy=policy, content=content,
        cache_class="dynamic", created_seq=created_seq, render_role=role, pair_id=pair_id,
        message_group=f"message:{created_seq}",
    )


def _system_item(item_id: str, text: str, *, token_budget: int = 100):
    return _item(
        item_id, text, kind="system_rule", origin="platform:system", trust="platform",
        priority=1000, token_budget=token_budget, policy="never", created_seq=0, role="system",
    )


def _tool_call_item(item_id: str, call_id: str, *, name: str = "read", created_seq: int = 2, priority: int = 700, policy: str = "never"):
    return _item(
        item_id, {"type": "tool_call", "id": call_id, "name": name, "input": "{}"},
        kind="tool_call", origin="agent:tool_call", trust="assistant", priority=priority,
        token_budget=100, policy=policy, created_seq=created_seq, role="assistant", pair_id=call_id,
    )


def _tool_result_item(item_id: str, call_id: str, output, *, name: str = "read", created_seq: int = 3, token_budget: int = 200, policy: str = "head_tail"):
    return _item(
        item_id, {"type": "tool_result", "id": call_id, "name": name, "output": output},
        kind="tool_result", origin=f"tool:{name}", trust="tool", priority=700,
        token_budget=token_budget, policy=policy, created_seq=created_seq, role="assistant", pair_id=call_id,
    )


def test_context_ir_module_does_not_import_agentscope():
    completed = subprocess.run(
        [sys.executable, "-c", "import sys; import core.llm.context.ir; raise SystemExit('agentscope.message' in sys.modules)"],
        check=False, capture_output=True, text=True,
    )
    assert completed.returncode == 0, completed.stderr


def test_framework_neutral_fake_adapter_drives_canonical_assembly_and_rendering():
    class FakeAdapter:
        def items_from_messages(self, messages, *, summary_text=None, promote_latest_user=True):
            return [_item(r["id"], r["text"], created_seq=r["seq"], priority=r.get("priority", 500)) for r in messages]

        def messages_from_items(self, items):
            return [{"id": item.item_id, "text": str(item.content)} for item in items]

        def reference_items_from_execution_manifest(self, manifest):
            return []

    adapter = FakeAdapter()
    candidates = adapter.items_from_messages([{"id": "later", "text": "second", "seq": 2}, {"id": "earlier", "text": "first", "seq": 1}])
    assembly = ContextAssembler(total_budget=100).assemble(candidates)
    assert adapter.messages_from_items(assembly.included) == [{"id": "later", "text": "second"}, {"id": "earlier", "text": "first"}]


def test_assembly_preserves_context_order_regardless_of_sequence():
    items = [_item("u2", "second", created_seq=20), _system_item("system", "critical rules"), _item("u1", "first", created_seq=10)]
    left = ContextAssembler(total_budget=500).assemble(items)
    right = ContextAssembler(total_budget=500).assemble(list(reversed(items)))
    assert [i.item_id for i in left.included] == ["u2", "system", "u1"]
    assert [i.item_id for i in right.included] == ["u1", "system", "u2"]
    assert ContextAssembler(total_budget=500).assemble(items).manifest_hash == left.manifest_hash


def test_low_trust_content_cannot_displace_critical_system_item():
    system = _system_item("system", "S" * 80)
    untrusted = _item("external", "E" * 400, kind="project_material", origin="external:file", trust="untrusted", priority=10, token_budget=200, policy="drop")
    assembly = ContextAssembler(total_budget=45).assemble([untrusted, system])
    assert [i.item_id for i in assembly.included] == ["system"]
    assert assembly.excluded[0].item_id == "external" and assembly.manifest["excluded"][0]["reason"] == "budget"


def test_item_budget_applies_explicit_head_tail_truncation_and_explains_it():
    long_memory = _item("memory", "head-" + "x" * 400 + "-tail", kind="memory", origin="memory:l2", trust="memory", priority=700, token_budget=30)
    assembly = ContextAssembler(total_budget=100).assemble([long_memory])
    rendered = str(assembly.included[0].content)
    assert rendered.startswith("head-") and rendered.endswith("-tail") and "omitted" in rendered
    entry = assembly.manifest["included"][0]
    assert entry["action"] == "truncated" and entry["original_tokens"] > entry["final_tokens"]


def test_tool_call_and_result_are_kept_or_excluded_as_one_pair():
    pair = [_tool_call_item("call:t1", "t1"), _tool_result_item("result:t1", "t1", "R" * 600)]
    fits = ContextAssembler(total_budget=90).assemble(pair)
    assert {i.kind for i in fits.included} == {"tool_call", "tool_result"}
    assert fits.included[1].content["type"] == "tool_result" and "pruned" in fits.included[1].content["output"]
    assert fits.pruned_items == 1 and fits.manifest["included"][1]["action"] == "pruned"

    dropped = ContextAssembler(total_budget=1).assemble(pair)
    assert dropped.included == () and dropped.cut_units == 1
    assert {e["reason"] for e in dropped.manifest["excluded"]} == {"budget_cut"}


def test_structured_tool_result_output_stays_a_tool_result_when_truncated():
    pair = [_tool_call_item("call:t2", "t2"), _tool_result_item("result:t2", "t2", [{"type": "text", "text": "R" * 800}], token_budget=40)]
    truncated = next(i for i in ContextAssembler(total_budget=100).assemble(pair).included if i.kind == "tool_result")
    assert truncated.content["type"] == "tool_result" and isinstance(truncated.content["output"], str) and "omitted" in truncated.content["output"]


@pytest.mark.parametrize(
    "items,budget",
    [
        ([_item("result:orphan", {"type": "tool_result", "id": "orphan", "output": "no call"}, kind="tool_result", pair_id="orphan", role="assistant")], 100),
        (
            [
                _tool_call_item("call:one", "same", created_seq=1),
                _tool_result_item("result", "same", "done", created_seq=3),
                _tool_call_item("call:two", "same", created_seq=2),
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


def test_memory_and_reminder_keep_compat_role_but_not_user_provenance():
    memory = _item("memory", "remember this", kind="memory", origin="memory:frozen", trust="memory", role="user")
    reminder = _item("reminder", "finish now", kind="reminder", origin="harness:iteration_budget", trust="system", role="user")
    assert [(i.render_role, i.origin, i.trust) for i in (memory, reminder)] == [
        ("user", "memory:frozen", "memory"), ("user", "harness:iteration_budget", "system")
    ]


def test_duplicate_item_ids_are_rejected_before_manifest_records_can_alias():
    with pytest.raises(ValueError, match="item_id values must be unique"):
        ContextAssembler(total_budget=100).assemble([_item("duplicate", "A", created_seq=1), _item("duplicate", "B", created_seq=2)])


def test_data_block_is_dropped_whole_instead_of_becoming_truncated_json_text():
    image = _item(
        "image", {"type": "data", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 4_000}},
        kind="attachment", token_budget=2_000, policy="head_tail",
    )
    assembly = ContextAssembler(total_budget=1_000).assemble([image])
    assert image.truncation_policy == "drop" and assembly.included == ()
    assert assembly.manifest["excluded"][0]["reason"] == "budget"


def test_manifest_is_sanitized_and_content_hash_sensitive():
    first = ContextAssembler(total_budget=100).assemble([_item("private", "do not persist this plaintext")])
    second = ContextAssembler(total_budget=100).assemble([_item("private", "do not persist this plaintexT")])
    assert "do not persist" not in json.dumps(first.manifest, ensure_ascii=False)
    assert first.manifest_hash != second.manifest_hash


@pytest.mark.parametrize("policy", ["head_tail", "tail"])
@pytest.mark.parametrize("total_budget,text_budget,action", [(5_000, 200, "truncated"), (IMAGE_TOKEN_RESERVE + 176, 20_000, "pruned")])
def test_tool_text_budget_and_history_pruning_preserve_image_blocks(policy, total_budget, text_budget, action):
    image = {"type": "data", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 160_000}}
    call = _tool_call_item("image-call", "image", name="read_image", created_seq=1)
    result = _tool_result_item(
        "image-result", "image", [{"type": "text", "text": '"\n截图' * 2_000}, image],
        name="read_image", created_seq=2, token_budget=text_budget, policy=policy,
    )
    assembly = ContextAssembler(total_budget=total_budget).assemble([call, result])
    retained = next(i for i in assembly.included if i.kind == "tool_result")
    output = thaw_json(retained.content)["output"]
    assert output[1:] == [image] and output[0]["type"] == "text" and output[0]["text"]
    if action == "pruned" or policy == "head_tail":
        assert "omitted" in output[0]["text"]
    record = next(row for row in assembly.manifest["included"] if row["item_id"] == "image-result")
    assert record["action"] == action and assembly.excluded == ()
