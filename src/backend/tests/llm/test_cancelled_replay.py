"""Cancelled display tails must survive model-facing history reload."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from core.chat.compaction.history import normalize_rows


def _step(blocks, **extra):
    return {"schema": "harness.steps.v1", "kind": "assistant", "blocks": blocks, **extra}


def _row(content: str, steps: list[dict], *, thinking=None, tool_calls=None):
    return SimpleNamespace(
        role="assistant",
        content=content,
        thinking=thinking,
        tool_calls=tool_calls,
        extra_data={"cancelled": True},
        model_steps=steps,
    )


def _joined_text(rows) -> str:
    return "".join(b.get("text", "") for r in rows for b in r["content"])


@pytest.mark.parametrize(
    "content,steps,extra_kwargs,expected_text,forbidden",
    [
        (
            "finished answer\npartial answer",
            [_step([{"type": "text", "text": "finished answer"}], provider="deepseek", model="m", protocol="openai_chat")],
            {"thinking": [{"content": "unfinished private reasoning"}], "tool_calls": []},
            "finished answer\npartial answer\n\n[本轮回答被用户中断]",
            "unfinished private reasoning",
        ),
        (
            "answer",
            [_step([{"type": "text", "text": "answer"}])],
            {},
            "answer\n\n[本轮回答被用户中断]",
            None,
        ),
        (
            "answer tail",
            [_step([None, {"type": "text", "text": "answer"}])],
            {},
            "answer tail\n\n[本轮回答被用户中断]",
            None,
        ),
    ],
    ids=["tail-without-repeat", "completed-not-appended-twice", "tolerates-invalid-blocks"],
)
def test_cancelled_tail_exact_text_replay(content, steps, extra_kwargs, expected_text, forbidden):
    rows = normalize_rows([_row(content, steps, **extra_kwargs)])
    assert _joined_text(rows) == expected_text
    if forbidden:
        assert forbidden not in str(rows)
    if content == "answer":
        assert rows == [{"role": "assistant", "content": [{"type": "text", "text": expected_text}]}]


def test_divergent_display_is_preserved_without_guessing_a_native_step():
    steps = [_step([{"type": "text", "text": "recorded answer"}])]
    original = deepcopy(steps)
    result = normalize_rows([_row("different displayed draft", steps)])
    rendered = str(result)
    assert "recorded answer" in rendered and "different displayed draft" in rendered and "与完整步骤记录不一致" in rendered
    assert steps == original


def test_cancelled_tail_survives_a_record_with_invalid_blocks():
    row = SimpleNamespace(
        role="assistant",
        content="answer tail",
        thinking=None,
        tool_calls=None,
        extra_data={"cancelled": True},
        model_steps=[
            {
                "schema": "harness.steps.v1",
                "kind": "assistant",
                "blocks": [None, {"type": "text", "text": "answer"}],
            }
        ],
    )
    rows = normalize_rows([row])
    text = "".join(b.get("text", "") for r in rows for b in r["content"])
    assert text == "answer tail\n\n[本轮回答被用户中断]"


def test_cancel_after_answer_replacement_does_not_repeat_the_last_answer():
    steps = [_step([{"type": "text", "text": "earlier progress"}]), _step([{"type": "text", "text": "revised answer"}])]
    text = _joined_text(normalize_rows([_row("revised answer", steps)]))
    assert text.count("revised answer") == 1 and "与完整步骤记录不一致" not in text
