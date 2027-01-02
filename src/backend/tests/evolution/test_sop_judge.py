"""The semantic gate after the rule gates: anything but a clear yes is a refusal."""

import asyncio

import pytest
from core.evolution.assessment import sop_judge
from core.evolution.assessment.sop_judge import adjudicate_sequence_sop


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        pytest.param(
            '{"worthy": true, "reason": "步骤有区分度", "trigger": "周期性销售报告"}',
            (True, "步骤有区分度", "周期性销售报告", False),
            id="worthy",
        ),
        pytest.param(
            '{"worthy": false, "reason": "不携带过程知识", "trigger": ""}',
            (False, "不携带过程知识", "", False),
            id="generic_combination",
        ),
        # A reasoning model narrates before it answers; the last valid object wins.
        pytest.param(
            '先看第一个问题……{"worthy": true, "reason": "ok", "trigger": "周报请求"}',
            (True, "ok", "周报请求", False),
            id="reasoning_noise",
        ),
        pytest.param(
            "我觉得这个提案还不错，可以通过。", (False, None, None, False), id="unparseable"
        ),
        # Refused, but distinguishable from a rejected proposal.
        pytest.param(None, (False, None, None, True), id="model_unreachable"),
    ],
)
def test_only_a_parseable_yes_passes(monkeypatch, reply, expected):
    async def fake_llm(prompt, timeout_s, *, max_tokens=800):
        return reply

    monkeypatch.setattr(sop_judge, "run_llm_with_prompt", fake_llm)
    verdict = asyncio.run(
        adjudicate_sequence_sop(
            representative="帮我生成本周销售周报",
            objectives=["帮我生成本周销售周报", "出一版这周的销售周报"],
            tool_sequence=["search", "verify", "chart", "export"],
            occasions=6,
            support=6,
            success_rate=0.9,
        )
    ).to_dict()
    worthy, reason, trigger, unavailable = expected
    assert (verdict["worthy"], verdict["judge_unavailable"]) == (worthy, unavailable)
    if reason is not None:
        assert (verdict["reason"], verdict["trigger"]) == (reason, trigger)
