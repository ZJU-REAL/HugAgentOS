"""LLM write gate: deterministic evidence bypasses the LLM; failures retry.

The gate exists because the regex classify is deliberately loose (procedural has
no keyword gate), so without it the default is to extract-and-write on nearly
every substantive turn. The gate may only narrow candidates. Infrastructure
failure is not approval: the durable outbox retries it and eventually
quarantines it for inspection.
"""

import pytest
from core.memory.writing import gate as G
from core.memory.writing.router import ExtractorType
from core.memory.writing.trajectory import RecentTrajectory

CANDIDATES = {ExtractorType.PROCEDURAL, ExtractorType.PREFERENCE}


def _mock_llm(monkeypatch, response):
    async def fake_llm(_prompt, *, timeout_s, max_tokens=800):
        return response

    monkeypatch.setattr(G, "run_llm_with_prompt", fake_llm)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply, approved",
    [
        ('{"classes": ["procedural"]}', {ExtractorType.PROCEDURAL}),
        ('{"classes": []}', set()),
        # Never nominated, so approving it cannot add it.
        ('{"classes": ["identity", "preference"]}', {ExtractorType.PREFERENCE}),
        ('{"classes": ["procedural", "facts", 42]}', {ExtractorType.PROCEDURAL}),
        ('这是一条做事方式……最终结论：\n{"classes": ["procedural"]}', {ExtractorType.PROCEDURAL}),
    ],
)
async def test_the_gate_only_narrows_the_candidates(monkeypatch, reply, approved):
    _mock_llm(monkeypatch, reply)
    assert await G.llm_write_gate("u", "a", set(CANDIDATES), timeout_s=5) == approved


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message, evidence, kept",
    [
        (
            "你把链接下载到沙盒再交付",
            {"trajectory": RecentTrajectory("失败 → 用户改法 → 成功", verified_correction=True)},
            {ExtractorType.PROCEDURAL},
        ),
        ("请记住我以后都要简洁回答", {}, CANDIDATES),
    ],
)
async def test_deterministic_evidence_never_asks_the_llm(monkeypatch, message, evidence, kept):
    async def forbidden_llm(*_args, **_kwargs):
        raise AssertionError("must not ask the LLM for permission")

    monkeypatch.setattr(G, "run_llm_with_prompt", forbidden_llm)
    assert await G.llm_write_gate(message, "好的", set(CANDIDATES), timeout_s=5, **evidence) == kept


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [None, "我认为这轮对话很有价值"])
async def test_an_unusable_verdict_requires_retry(monkeypatch, reply):
    _mock_llm(monkeypatch, reply)
    with pytest.raises(G.MemoryGateUnavailable):
        await G.llm_write_gate("u", "a", set(CANDIDATES), timeout_s=5)
