"""truncate_text keeps its exact cut while finding it without O(n²) re-encoding."""
from __future__ import annotations

import json
import random
import time

from core.agent.context.content import truncate_text
from core.agent.subagents import sessions


def test_cut_fills_the_budget_and_keeps_only_the_ends():
    rng = random.Random(7)
    marker = "\n[… omitted …]\n"
    for _ in range(1000):
        chars = rng.sample(["a", " ", "\n", "é", "机", "😀", "…", '"'], rng.randint(1, 8))
        text = "".join(rng.choice(chars) for _ in range(rng.randint(0, 1000)))
        max_tokens = rng.choice([0, 1, 5, 9, 10, 11, 20, 100, 300])
        for tail_only in (False, True):
            result = truncate_text(text, max_tokens, tail_only=tail_only)
            size, limit = len(result.encode("utf-8")), max_tokens * 4
            if len(text.encode("utf-8")) <= limit:
                assert result == text
                continue
            # At most one character (4 bytes) short of the budget, never over it.
            assert max(0, limit - 4) < size <= limit or max_tokens == 0 == size
            head, cut, tail = result.partition(marker)
            if tail_only:
                assert text.endswith(result)
            else:
                assert text.startswith(head) and text.endswith(tail)
                assert bool(cut) is (limit >= 40)


def test_cjk_tool_result_just_over_budget_is_cut_quickly():
    # A 20k-token budget and a CJK result 84 tokens over it took ~1.5 s per
    # call when every removed character re-encoded the whole candidate.
    text = ("机构编制表人员信息台账查询结果，" * 6000)[: 20_084 * 4 // 3]
    started = time.perf_counter()
    for _ in range(20):
        result = truncate_text(text, 20_000)
    elapsed = time.perf_counter() - started
    assert len(result.encode("utf-8")) <= 80_000
    assert result.startswith(text[:100]) and result.endswith(text[-100:])
    assert elapsed < 1.0, f"20 cuts took {elapsed:.2f}s"


def test_subagent_payload_drops_the_same_turns_quickly():
    messages = [{"role": "user", "content": "原始任务"}] + [
        {"role": "assistant" if i % 2 else "tool", "content": f"第{i}轮" + "结果" * (200 + i % 50)}
        for i in range(4000)
    ]
    started = time.perf_counter()
    payload = sessions._fit_payload({"agent_id": "a", "messages": list(messages)})
    elapsed = time.perf_counter() - started

    kept = json.loads(payload)["messages"]
    assert len(payload.encode("utf-8")) <= sessions._MAX_PAYLOAD_BYTES
    assert kept[0] == messages[0] and kept[-1] == messages[-1]
    # Oldest turns go first, and only as many as needed: one more would fit.
    dropped = len(messages) - len(kept)
    one_fewer = [messages[0]] + messages[dropped:]
    assert kept == [messages[0]] + messages[dropped + 1:]
    assert len(json.dumps({"agent_id": "a", "messages": one_fewer}, ensure_ascii=False).encode()) > (
        sessions._MAX_PAYLOAD_BYTES
    )
    assert elapsed < 1.0, f"fitting took {elapsed:.2f}s"
