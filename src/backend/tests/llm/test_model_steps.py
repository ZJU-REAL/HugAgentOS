"""The step record is the model's own history, written as it happened.

One entry per model response with the exact blocks the provider returned, one entry per
tool result as it entered the context. Replay yields the rows the agent held in memory,
so the next turn sends back what was actually said.
"""

import json

import pytest
from agentscope.message import TextBlock, ThinkingBlock, ToolCallBlock, ToolResultBlock
from core.agent.context import model_steps as M
from core.agent.context import tool_media_store
from sqlalchemy import text as sql
from tests.llm.context_test_support import media_db  # noqa: F401

PIXELS = "iVBORw0KGgo="


def _assistant(*blocks):
    return M.record_assistant_step(
        blocks, provider="deepseek", model="deepseek-v4", protocol="openai_chat"
    )


def _calls(*call_ids):
    return _assistant(
        *(ToolCallBlock(type="tool_call", id=i, name="search", input="{}") for i in call_ids)
    )


def _answer(text="answer"):
    return _assistant(TextBlock(type="text", text=text))


def _result(call_id, output="ok", state="success"):
    return M.record_tool_result_step(
        ToolResultBlock(type="tool_result", id=call_id, name="search", output=output, state=state)
    )


def _media_result(data=PIXELS):
    image = {
        "type": "data",
        "source": {"type": "base64", "media_type": "image/png", "data": data},
        "name": "/workspace/page-3.png",
    }
    output = [{"type": "text", "text": "caption"}, image]
    return M.record_tool_result_step(
        {"type": "tool_result", "id": "c1", "name": "shot", "output": output}
    )


def test_steps_keep_the_provider_blocks_verbatim_with_their_origin():
    step = _assistant(
        ThinkingBlock(type="thinking", thinking="先查", signature="sig-A"),
        ToolCallBlock(type="tool_call", id="c1", name="search", input='{"q": 1}'),
    )
    origin = {"provider": "deepseek", "model": "deepseek-v4", "protocol": "openai_chat"}
    assert step["kind"] == "assistant" and origin.items() <= step.items()
    thinking, call = step["blocks"]
    # Provider-specific extra fields travel with the reasoning; transport ids do not.
    assert thinking["signature"] == "sig-A" and "id" not in thinking
    assert call == {"type": "tool_call", "id": "c1", "name": "search", "input": '{"q": 1}'}

    output = [TextBlock(type="text", text="hit 3")]
    [result] = _result("c1", output=output, state="error")["blocks"]
    assert result == {
        "type": "tool_result",
        "id": "c1",
        "name": "search",
        "output": [{"type": "text", "text": "hit 3"}],
        "state": "error",
    }

    replayed = M.replay_rows([step])[0]["content"][0]
    assert (replayed["thinking"], replayed["signature"]) == ("先查", "sig-A")
    assert (replayed["provider"], replayed["model"]) == ("deepseek", "deepseek-v4")


# ── Media ────────────────────────────────────────────────────────────────────


def test_media_is_stored_once_by_reference_and_restored_for_the_model(media_db):  # noqa: F811
    steps = [_media_result(), _media_result()]
    rows = M.replay_rows(steps)
    # Neither the record nor the replayed history (saved in run snapshots) carries pixels.
    assert PIXELS not in json.dumps([steps, rows])
    caption, stored = rows[0]["content"][0]["output"]
    assert caption == {"type": "text", "text": "caption"}
    assert stored["source"]["type"] == "stored" and stored["name"] == "/workspace/page-3.png"
    with media_db.connect() as conn:
        assert conn.execute(sql("select count(*) from tool_media_blobs")).scalar() == 1

    media = tool_media_store.hydrate_rows(rows)[0]["content"][0]["output"][1]
    assert media["source"] == {"type": "base64", "media_type": "image/png", "data": PIXELS}
    assert media["name"] == "/workspace/page-3.png"


def test_hydrating_a_history_costs_at_most_one_query(media_db, monkeypatch):  # noqa: F811
    plain = M.replay_rows([_result("c1", "plain text")])
    rows = [
        row for i in range(4) for row in M.replay_rows([_media_result(data=f"iVBORw0KGgo{i}=")])
    ]
    tool_media_store.reset_cache()
    queries = []
    load = tool_media_store._load
    monkeypatch.setattr(
        tool_media_store, "_load", lambda digests: queries.append(list(digests)) or load(digests)
    )
    assert tool_media_store.hydrate_rows(plain) == plain and queries == []
    hydrated = tool_media_store.hydrate_rows(rows)
    assert [len(digests) for digests in queries] == [4]
    assert all(row["content"][0]["output"][1]["source"]["type"] == "base64" for row in hydrated)


def test_lost_media_is_reported_as_unavailable_not_silently_described(media_db):  # noqa: F811
    rows = M.replay_rows([_media_result()])
    tool_media_store.reset_cache()
    with media_db.begin() as conn:
        conn.execute(sql("delete from tool_media_blobs"))
    note = tool_media_store.hydrate_rows(rows)[0]["content"][0]["output"][1]
    assert note["type"] == "text"
    assert "can no longer be loaded" in note["text"] and "Do not guess" in note["text"]


# ── Replay and the stored shape ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "record,expected",
    [
        (
            [_calls("a"), _result("a", "rA"), _calls("b"), _result("b", "rB"), _answer()],
            [["a"], [("a", "rA")], ["b"], [("b", "rB")], ["answer"]],
        ),
        (
            [_calls("a", "b"), _result("a", "rA"), _result("b", "rB"), _answer()],
            [["a", "b"], [("a", "rA"), ("b", "rB")], ["answer"]],
        ),
        # A run that died mid-tool, written before its ledger was closed.
        ([_calls("a")], [["a"], [("a", None)]]),
        # A real result recorded after the next model response moves to its call.
        ([_calls("a"), _answer(), _result("a", "late")], [["a"], [("a", "late")], ["answer"]]),
        (
            [_calls("a"), _calls("b"), _result("b", "real"), _answer()],
            [["a"], [("a", None)], ["b"], [("b", "real")], ["answer"]],
        ),
        (
            [_calls("a", "b"), _result("b", "real"), _answer()],
            [["a", "b"], [("b", "real"), ("a", None)], ["answer"]],
        ),
    ],
    ids=["serial", "parallel", "dangling", "late", "missing-middle", "missing-parallel"],
)
def test_replay_pairs_every_call_with_its_result(record, expected):
    before = json.dumps(record, sort_keys=True)
    rows = M.replay_rows(record)
    assert [row["role"] for row in rows] == [
        "tool" if isinstance(step[0], tuple) else "assistant" for step in expected
    ]
    for row, blocks in zip(rows, expected, strict=True):
        for block, want in zip(row["content"], blocks, strict=True):
            if block["type"] == "tool_result":
                assert block["id"] == want[0]
                if want[1] is None:
                    assert block["state"] == "interrupted" and "interrupted" in block["output"]
                else:
                    assert block["output"] == want[1]
            else:
                assert want == (block["id"] if block["type"] == "tool_call" else block["text"])

    # The stored shape replays the same, is a fixed point, and nothing is mutated.
    stored = M.canonical_steps(record)
    assert M.canonical_steps(stored) == stored
    assert _undated(M.replay_rows(stored)) == _undated(rows)
    assert json.dumps(record, sort_keys=True) == before


def _undated(rows):
    return [
        [{k: v for k, v in block.items() if k != "created_at"} for block in row["content"]]
        for row in rows
    ]


def test_replay_does_not_rebuild_a_record_in_the_stored_shape(monkeypatch):
    """Cost property: a stored-shape record is checked once, never rebuilt."""
    steps = M.canonical_steps([_calls("c1"), _result("c1")])
    monkeypatch.setattr(M, "canonical_steps", lambda steps: pytest.fail("rebuilt"))
    M.replay_rows(steps)
    M.assistant_row_replay(content="x", model_steps=steps)


def test_cancelled_turn_is_marked_at_the_end_of_the_last_answer():
    [row] = M.replay_rows([_answer("我先看看")], cancelled=True)
    assert [block["text"] for block in row["content"]] == ["我先看看\n\n[本轮回答被用户中断]"]

    rows = M.replay_rows([_calls("c1"), _result("c1")], cancelled=True)
    marker = [{"type": "text", "text": "[本轮回答被用户中断]"}]
    assert rows[-1] == {"role": "assistant", "content": marker}


def test_replace_final_text_rewrites_only_the_last_answer_text():
    thinking = ThinkingBlock(type="thinking", thinking="B")
    steps = [_calls("c1"), _result("c1")]
    steps.append(_assistant(thinking, TextBlock(type="text", text="draft")))
    untouched = json.dumps(steps[:2])
    M.replace_final_text(steps, "revised")
    kept, text = steps[-1]["blocks"]
    assert kept["thinking"] == "B" and text == {"type": "text", "text": "revised"}
    assert json.dumps(steps[:2]) == untouched


def test_assistant_history_uses_only_canonical_steps_or_plain_body():
    [row] = M.assistant_row_replay(content="body", model_steps=[_answer("from steps")])
    assert row["content"][0]["text"] == "from steps"
    [row] = M.assistant_row_replay(content="body", model_steps=None)
    assert row == {"role": "assistant", "content": [{"type": "text", "text": "body"}]}
    assert M.assistant_row_replay(content="", model_steps=[]) == []


def test_explode_history_rows_splits_an_accumulated_assistant_row_per_step():
    blocks = [
        {"type": "thinking", "thinking": "A"},
        {"type": "tool_call", "id": "c1", "name": "s", "input": "{}"},
        {"type": "tool_result", "id": "c1", "name": "s", "output": "r"},
        {"type": "thinking", "thinking": "B"},
        {"type": "text", "text": "done"},
    ]
    user = {"role": "user", "content": "q"}
    rows = M.explode_history_rows([user, {"role": "assistant", "content": blocks}])
    assert [row["role"] for row in rows] == ["user", "assistant", "tool", "assistant"]
    assert rows[1]["content"] == blocks[:2] and rows[3]["content"] == blocks[3:]
