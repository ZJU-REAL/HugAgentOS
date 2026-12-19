"""The step record is the model's own history, written as it happened.

One entry per model response with the exact blocks the provider returned, one
entry per tool result as it entered the context. Replay yields the same row
sequence the agent held in memory, so the next turn sends back what was
actually said — never a reassembly guessed from separate columns.
"""

import json

import pytest
from agentscope.message import TextBlock, ThinkingBlock, ToolCallBlock, ToolResultBlock
from core.llm.runtime import model_steps as M


@pytest.fixture
def media_db(tmp_path, monkeypatch):
    """把媒体表指向一个临时 SQLite 库，并清掉取回缓存。"""
    from core.db.models import ToolMediaBlob
    from core.llm.runtime import tool_media_store
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path}/media.db")
    ToolMediaBlob.__table__.create(engine, checkfirst=True)
    monkeypatch.setattr(tool_media_store, "SessionLocal", sessionmaker(bind=engine))
    tool_media_store.reset_cache()
    yield engine
    tool_media_store.reset_cache()


def _assistant(*blocks, provider="deepseek", model="deepseek-v4"):
    return M.record_assistant_step(blocks, provider=provider, model=model, protocol="openai_chat")


def _result(call_id, output="ok", state="success"):
    return M.record_tool_result_step(
        ToolResultBlock(type="tool_result", id=call_id, name="search", output=output, state=state)
    )


def test_assistant_step_keeps_the_provider_blocks_verbatim_with_their_origin():
    step = _assistant(
        ThinkingBlock(type="thinking", thinking="先查", signature="sig-A"),
        TextBlock(type="text", text="查一下"),
        ToolCallBlock(type="tool_call", id="c1", name="search", input='{"q": 1}'),
    )

    assert step["kind"] == "assistant"
    assert (step["provider"], step["model"], step["protocol"]) == (
        "deepseek",
        "deepseek-v4",
        "openai_chat",
    )
    assert [b["type"] for b in step["blocks"]] == ["thinking", "text", "tool_call"]
    # Provider-specific extra fields travel with the reasoning; transport ids do not.
    assert step["blocks"][0]["signature"] == "sig-A"
    assert "id" not in step["blocks"][0] and "id" not in step["blocks"][1]
    assert step["blocks"][2] == {
        "type": "tool_call",
        "id": "c1",
        "name": "search",
        "input": '{"q": 1}',
    }


def test_tool_result_step_records_the_bounded_output_and_state():
    step = _result("c1", output=[TextBlock(type="text", text="hit 3")], state="error")
    assert step["blocks"] == [
        {
            "type": "tool_result",
            "id": "c1",
            "name": "search",
            "output": [{"type": "text", "text": "hit 3"}],
            "state": "error",
        }
    ]


def _media_result(data_b64="iVBORw0KGgo=", media_type="image/png"):
    return M.record_tool_result_step(
        {
            "type": "tool_result",
            "id": "c1",
            "name": "shot",
            "output": [
                {"type": "text", "text": "caption"},
                {
                    "type": "data",
                    "source": {
                        "type": "base64",
                        "media_type": media_type,
                        "data": data_b64,
                    },
                    "name": "/workspace/page-3.png",
                },
            ],
        }
    )


def test_media_is_recorded_by_reference_not_inlined_and_not_dropped(media_db):
    """媒体按引用落库：行里没有 base64，但引用能把原件取回来。"""
    output = _media_result()["blocks"][0]["output"]

    assert output[0] == {"type": "text", "text": "caption"}
    assert output[1]["type"] == "data"
    assert output[1]["source"]["type"] == "stored"
    assert output[1]["source"]["media_type"] == "image/png"
    assert output[1]["name"] == "/workspace/page-3.png"
    # 大块 base64 不进这一列
    assert "iVBORw0KGgo=" not in json.dumps(output)


def test_replay_keeps_the_reference_so_snapshots_do_not_carry_pixels(media_db):
    """回放交出的是引用，不是像素——这段历史还要被 JSON 化写进运行快照。"""
    rows = M.replay_rows([_media_result()])

    assert rows[0]["content"][0]["output"][1]["source"]["type"] == "stored"
    assert "iVBORw0KGgo=" not in json.dumps(rows)
    assert "omitted" not in json.dumps(rows)


def test_context_assembly_hands_the_model_the_same_pixels_a_later_turn(media_db):
    """装配上下文那一步把引用换回原图，模型下一轮看到的还是当时那张。"""
    from core.llm.runtime.tool_media_store import hydrate_rows

    media = hydrate_rows(M.replay_rows([_media_result()]))[0]["content"][0]["output"][1]

    assert media["source"] == {
        "type": "base64",
        "media_type": "image/png",
        "data": "iVBORw0KGgo=",
    }
    assert media["name"] == "/workspace/page-3.png"


def test_hydrating_many_media_refs_costs_one_query(media_db):
    """整段历史只查一次库——每个媒体块查一次会把读历史变成 N+1。"""
    from core.llm.runtime import tool_media_store

    rows = [
        row
        for index in range(4)
        for row in M.replay_rows([_media_result(data_b64=f"iVBORw0KGgo{index}=")])
    ]
    tool_media_store.reset_cache()

    calls = []
    original = tool_media_store._load
    tool_media_store._load = lambda digests: (
        calls.append(list(digests)),
        original(digests),
    )[1]
    try:
        hydrated = tool_media_store.hydrate_rows(rows)
    finally:
        tool_media_store._load = original

    assert len(calls) == 1 and len(calls[0]) == 4
    assert all(row["content"][0]["output"][1]["source"]["type"] == "base64" for row in hydrated)


def test_history_without_media_is_returned_untouched(media_db):
    """没有媒体的历史不查库。"""
    from core.llm.runtime import tool_media_store

    rows = M.replay_rows([_result("c1", "plain text")])
    original = tool_media_store._load
    tool_media_store._load = lambda digests: pytest.fail("不该为没有媒体的历史查库")
    try:
        assert tool_media_store.hydrate_rows(rows) == rows
    finally:
        tool_media_store._load = original


def test_the_same_image_read_twice_is_stored_once(media_db):
    """内容寻址：同一张图读几次只落一份，重复读图不会把库撑大。"""
    from sqlalchemy import text

    first = _media_result()["blocks"][0]["output"][1]["source"]["sha256"]
    second = _media_result()["blocks"][0]["output"][1]["source"]["sha256"]

    assert first == second
    with media_db.connect() as conn:
        assert conn.execute(text("select count(*) from tool_media_blobs")).scalar() == 1


def test_lost_media_is_reported_as_unavailable_not_silently_described(media_db):
    """引用还在但原件没了：明说不可用，绝不退回成一段像内容的文字。"""
    from core.llm.runtime import tool_media_store
    from sqlalchemy import text

    rows = M.replay_rows([_media_result()])
    tool_media_store.reset_cache()
    with media_db.begin() as conn:
        conn.execute(text("delete from tool_media_blobs"))

    note = tool_media_store.hydrate_rows(rows)[0]["content"][0]["output"][1]
    assert note["type"] == "text"
    assert "can no longer be loaded" in note["text"]
    assert "Do not guess" in note["text"]


def test_replay_reproduces_three_serial_steps_in_order_without_duplication():
    steps = [
        _assistant(
            ThinkingBlock(type="thinking", thinking="A"),
            ToolCallBlock(type="tool_call", id="c1", name="s", input="{}"),
        ),
        _result("c1", "rA"),
        _assistant(
            ThinkingBlock(type="thinking", thinking="B"),
            ToolCallBlock(type="tool_call", id="c2", name="s", input="{}"),
        ),
        _result("c2", "rB"),
        _assistant(
            ThinkingBlock(type="thinking", thinking="C"),
            TextBlock(type="text", text="done"),
        ),
    ]

    rows = M.replay_rows(steps)

    assert [r["role"] for r in rows] == [
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
    ]
    assert [
        b["thinking"]
        for r in rows
        if r["role"] == "assistant"
        for b in r["content"]
        if b["type"] == "thinking"
    ] == ["A", "B", "C"]
    assert [b["id"] for r in rows if r["role"] == "tool" for b in r["content"]] == [
        "c1",
        "c2",
    ]
    assert rows[-1]["content"][-1]["type"] == "text"
    assert rows[-1]["content"][-1]["text"] == "done"
    assert rows[-1]["content"][-1]["created_at"] is not None


def test_replay_keeps_two_parallel_calls_in_one_step_with_both_results_after_it():
    steps = [
        _assistant(
            ThinkingBlock(type="thinking", thinking="并行"),
            ToolCallBlock(type="tool_call", id="c1", name="a", input="{}"),
            ToolCallBlock(type="tool_call", id="c2", name="b", input="{}"),
        ),
        _result("c1", "ra"),
        _result("c2", "rb"),
        _assistant(TextBlock(type="text", text="done")),
    ]

    rows = M.replay_rows(steps)

    assert [r["role"] for r in rows] == ["assistant", "tool", "assistant"]
    assert [b["id"] for b in rows[0]["content"] if b["type"] == "tool_call"] == [
        "c1",
        "c2",
    ]
    assert [b["id"] for b in rows[1]["content"]] == ["c1", "c2"]


def test_replayed_thinking_carries_the_provider_that_produced_it():
    rows = M.replay_rows(
        [_assistant(ThinkingBlock(type="thinking", thinking="A", signature="sig"))]
    )
    block = rows[0]["content"][0]
    assert block["thinking"] == "A"
    assert (block["provider"], block["model"]) == ("deepseek", "deepseek-v4")
    assert block["signature"] == "sig"


def test_a_call_that_never_returned_is_closed_explicitly_in_the_stored_shape():
    steps = [_assistant(ToolCallBlock(type="tool_call", id="c1", name="s", input="{}"))]

    stored = M.canonical_steps(steps)

    assert [s["kind"] for s in stored] == ["assistant", "tool_result"]
    result = stored[1]["blocks"][0]
    assert result["id"] == "c1" and result["state"] == "interrupted"
    assert "interrupted" in result["output"]
    assert len(steps) == 1  # pure: the run's own ledger is not touched


def test_replay_expands_the_stored_record_as_is():
    """A record in the stored shape is what the model is shown, copied once."""
    steps = M.canonical_steps(
        [
            _assistant(
                ThinkingBlock(type="thinking", thinking="A"),
                ToolCallBlock(type="tool_call", id="c1", name="s", input="{}"),
            ),
            _result("c1", "rA"),
            _assistant(TextBlock(type="text", text="done")),
        ]
    )
    before = json.dumps(steps, sort_keys=True)

    rows = M.replay_rows(steps)

    assert [r["role"] for r in rows] == ["assistant", "tool", "assistant"]
    assert rows[1]["content"] == steps[1]["blocks"]
    assert rows[1]["content"][0] is not steps[1]["blocks"][0]
    assert json.dumps(steps, sort_keys=True) == before  # stored record never mutated


@pytest.mark.parametrize(
    "record",
    [
        # A run that died mid-tool, written before its ledger was closed.
        [_assistant(ToolCallBlock(type="tool_call", id="c1", name="s", input="{}"))],
        # A result recorded after the next model response.
        [
            _assistant(ToolCallBlock(type="tool_call", id="p", name="s", input="{}")),
            _assistant(TextBlock(type="text", text="answer")),
            _result("p", "late"),
        ],
    ],
    ids=["dangling", "late"],
)
def test_replay_never_emits_a_call_without_its_result(record):
    """A record a writer stored out of shape replays as its stored shape would."""
    before = json.dumps(record, sort_keys=True)

    rows = M.replay_rows(record)

    assert M.stored_record(record) != record
    assert rows == M.replay_rows(M.stored_record(record))
    assert [r["role"] for r in rows][:2] == ["assistant", "tool"]
    assert json.dumps(record, sort_keys=True) == before


def test_replay_does_not_rebuild_a_record_in_the_stored_shape(monkeypatch):
    """Cost property: a stored-shape record is checked once, never rebuilt."""
    calls = []
    original = M.canonical_steps
    monkeypatch.setattr(M, "canonical_steps", lambda steps: calls.append(1) or original(steps))
    steps = original(
        [_assistant(ToolCallBlock(type="tool_call", id="c1", name="s", input="{}")), _result("c1")]
    )
    M.replay_rows(steps)
    M.assistant_row_replay(content="x", model_steps=steps)
    assert calls == []


def test_canonical_steps_balances_the_record_at_rest():
    steps = M.canonical_steps(
        [
            _assistant(
                ToolCallBlock(type="tool_call", id="c1", name="s", input="{}"),
                ToolCallBlock(type="tool_call", id="c2", name="s", input="{}"),
            ),
            _result("c1"),
        ]
    )

    assert [s["kind"] for s in steps] == ["assistant", "tool_result", "tool_result"]
    assert steps[-1]["blocks"][0]["id"] == "c2"
    assert steps[-1]["blocks"][0]["state"] == "interrupted"
    # Idempotent: nothing left dangling.
    assert M.canonical_steps(steps) == steps


def test_cancelled_turn_is_marked_at_the_end_of_the_last_answer():
    rows = M.replay_rows([_assistant(TextBlock(type="text", text="我先看看"))], cancelled=True)
    assert len(rows[-1]["content"]) == 1
    assert rows[-1]["content"][0]["text"] == "我先看看\n\n[本轮回答被用户中断]"

    rows = M.replay_rows(
        [
            _assistant(ToolCallBlock(type="tool_call", id="c1", name="s", input="{}")),
            _result("c1"),
        ],
        cancelled=True,
    )
    assert rows[-1]["role"] == "assistant"
    assert rows[-1]["content"] == [{"type": "text", "text": "[本轮回答被用户中断]"}]


def test_replace_final_text_rewrites_only_the_last_answer_text():
    steps = [
        _assistant(
            ThinkingBlock(type="thinking", thinking="A"),
            ToolCallBlock(type="tool_call", id="c1", name="s", input="{}"),
        ),
        _result("c1"),
        _assistant(
            ThinkingBlock(type="thinking", thinking="B"),
            TextBlock(type="text", text="draft"),
        ),
    ]

    M.replace_final_text(steps, "revised")

    assert len(steps[-1]["blocks"]) == 2
    assert steps[-1]["blocks"][0]["thinking"] == "B"
    assert steps[-1]["blocks"][1] == {"type": "text", "text": "revised"}
    assert steps[0]["blocks"][1]["type"] == "tool_call"


def test_assistant_history_uses_only_canonical_steps_or_plain_body():
    steps = [_assistant(TextBlock(type="text", text="from steps"))]
    assert (
        M.assistant_row_replay(content="body", model_steps=steps)[0]["content"][0]["text"]
        == "from steps"
    )
    assert M.assistant_row_replay(content="body", model_steps=None) == [
        {"role": "assistant", "content": [{"type": "text", "text": "body"}]}
    ]
    assert M.assistant_row_replay(content="", model_steps=[]) == []


def test_explode_history_rows_splits_an_accumulated_assistant_row_per_step():
    history = [
        {"role": "user", "content": "q"},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "A"},
                {"type": "tool_call", "id": "c1", "name": "s", "input": "{}"},
                {"type": "tool_result", "id": "c1", "name": "s", "output": "r"},
                {"type": "thinking", "thinking": "B"},
                {"type": "text", "text": "done"},
            ],
        },
    ]

    rows = M.explode_history_rows(history)

    assert [r["role"] for r in rows] == ["user", "assistant", "tool", "assistant"]
    assert [b["type"] for b in rows[1]["content"]] == ["thinking", "tool_call"]
    assert [b["type"] for b in rows[3]["content"]] == ["thinking", "text"]


def test_missing_middle_plan_result_is_closed_before_the_next_assistant():
    steps = [
        _assistant(ToolCallBlock(type="tool_call", id="plan", name="update_plan", input="{}")),
        _assistant(ToolCallBlock(type="tool_call", id="search", name="search", input="{}")),
        _result("search", "real search result"),
        _assistant(TextBlock(type="text", text="answer")),
    ]
    rows = M.replay_rows(M.canonical_steps(steps))
    assert [r["role"] for r in rows] == [
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
    ]
    assert rows[1]["content"][0]["id"] == "plan"
    assert "not recorded" in rows[1]["content"][0]["output"]
    assert rows[3]["content"][0]["output"] == "real search result"
    assert len(steps) == 4


def test_late_real_result_is_moved_to_its_call_without_duplication():
    steps = [
        _assistant(ToolCallBlock(type="tool_call", id="plan", name="update_plan", input="{}")),
        _assistant(TextBlock(type="text", text="answer")),
        _result("plan", "actual recorded result"),
    ]
    rows = M.replay_rows(M.canonical_steps(steps))
    assert [r["role"] for r in rows] == ["assistant", "tool", "assistant"]
    assert rows[1]["content"][0]["output"] == "actual recorded result"
    assert len(steps) == 3
    steps = M.canonical_steps(steps)
    assert [s["kind"] for s in steps] == ["assistant", "tool_result", "assistant"]
    assert M.canonical_steps(steps) == steps


def test_parallel_group_with_one_missing_result_is_closed_before_answer():
    steps = [
        _assistant(
            ToolCallBlock(type="tool_call", id="a", name="update_plan", input="{}"),
            ToolCallBlock(type="tool_call", id="b", name="search", input="{}"),
        ),
        _result("b", "success"),
        _assistant(TextBlock(type="text", text="answer")),
    ]
    rows = M.replay_rows(M.canonical_steps(steps))
    assert [r["role"] for r in rows] == ["assistant", "tool", "assistant"]
    assert [b["id"] for b in rows[1]["content"]] == ["b", "a"]
    assert rows[1]["content"][0]["output"] == "success"


def test_canonical_shape_is_a_fixed_point():
    steps = M.canonical_steps(
        [
            _assistant(
                ToolCallBlock(type="tool_call", id="a", name="s", input="{}"),
                ToolCallBlock(type="tool_call", id="b", name="s", input="{}"),
            ),
            _assistant(TextBlock(type="text", text="answer")),
            _result("a", "late"),
        ]
    )
    assert M.canonical_steps(steps) == steps
