"""Cancelled display tails must survive model-facing history reload."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from core.chat.compaction.history import normalize_rows


def _step(blocks, **extra):
    return {"schema": "harness.steps.v1", "kind": "assistant", "blocks": blocks, **extra}


def _row(content: str, steps: list[dict], *, thinking=None):
    return SimpleNamespace(
        role="assistant",
        content=content,
        thinking=thinking,
        tool_calls=None,
        extra_data={"cancelled": True},
        model_steps=steps,
    )


def _joined_text(rows) -> str:
    return "".join(b.get("text", "") for r in rows for b in r["content"])


@pytest.mark.parametrize(
    "content,blocks",
    [
        ("finished answer\npartial answer", [{"type": "text", "text": "finished answer"}]),
        ("answer", [{"type": "text", "text": "answer"}]),
        ("answer tail", [None, {"type": "text", "text": "answer"}]),
    ],
    ids=["tail-without-repeat", "completed-not-appended-twice", "tolerates-invalid-blocks"],
)
def test_cancelled_tail_exact_text_replay(content, blocks):
    row = _row(content, [_step(blocks)], thinking=[{"content": "unfinished private reasoning"}])
    rows = normalize_rows([row])
    assert _joined_text(rows) == content + "\n\n[本轮回答被用户中断]"
    assert "unfinished private reasoning" not in str(rows)


def test_divergent_display_is_preserved_without_guessing_a_native_step():
    steps = [_step([{"type": "text", "text": "recorded answer"}])]
    original = deepcopy(steps)
    result = normalize_rows([_row("different displayed draft", steps)])
    rendered = str(result)
    assert "recorded answer" in rendered and "different displayed draft" in rendered and "与完整步骤记录不一致" in rendered
    assert steps == original


def test_cancel_after_answer_replacement_does_not_repeat_the_last_answer():
    steps = [_step([{"type": "text", "text": "earlier progress"}]), _step([{"type": "text", "text": "revised answer"}])]
    text = _joined_text(normalize_rows([_row("revised answer", steps)]))
    assert text.count("revised answer") == 1 and "与完整步骤记录不一致" not in text
