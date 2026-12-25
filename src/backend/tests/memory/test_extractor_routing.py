"""What the memory pipeline is willing to learn from a turn.

Two rules this file exists to hold:

1. **L2 stores procedures, not facts.** A fact is a snapshot that decays from
   the moment it is written; remembering it makes the system recall a stale
   number instead of looking the current one up. There is no fact extractor to
   fall back to.
2. **Long-term extraction is not keyword-gated.** A convention — or an identity
   or preference — is stated in whatever words the user happened to use, so a
   regex deciding before the model ever reads the turn drops everything phrased
   outside its list — silently, and indistinguishably from a turn that had
   nothing to teach. The LLM write gate can only narrow the candidate set, so a
   class the router fails to nominate is unrecoverable; substantive turns
   nominate identity, preference and procedural alike and let the gate judge.
"""

import pytest

from core.memory.context import MemoryContext
from core.memory.extractors.router import (
    ExtractorType,
    classify_conversation,
    run_extractors_with_timeout,
)

LONG_ANSWER = "好的，我按你说的口径重新算了一遍，" * 3


L1 = {ExtractorType.IDENTITY, ExtractorType.PREFERENCE}


@pytest.mark.parametrize(
    "question, answer, nominated, skipped",
    [
        # Substantive turns nominate every class, with no keyword in either language.
        (
            "算这个的时候记得把退货扣掉，不然跟财务对不上",
            LONG_ANSWER,
            {ExtractorType.PROCEDURAL} | L1,
            set(),
        ),
        (
            "Strip the test accounts out before you total this up",
            LONG_ANSWER,
            {ExtractorType.PROCEDURAL},
            set(),
        ),
        # Explicit cues still catch turns too short to clear the substance bar.
        ("我是研发中心的负责人", "好的", {ExtractorType.IDENTITY}, set()),
        ("以后回答简洁点", "好的", {ExtractorType.PREFERENCE}, set()),
        ("好的", "嗯", set(), set(ExtractorType)),
        ("查一下天气", "晴", set(), {ExtractorType.PROCEDURAL}),
        ("这个财务口径应该怎么算比较好", "", set(), {ExtractorType.PROCEDURAL}),  # never answered
    ],
)
def test_which_turns_are_examined(question, answer, nominated, skipped):
    classes = classify_conversation(question, answer)
    assert nominated <= classes and not classes & skipped


def test_graph_extraction_is_deployment_gated(monkeypatch):
    from types import SimpleNamespace

    from core.memory.extractors import router

    monkeypatch.setattr(
        router,
        "settings",
        SimpleNamespace(memory=SimpleNamespace(graph_enabled=True)),
    )
    classes = router.classify_conversation(
        "项目北斗依赖统一身份认证平台才能登录",
        LONG_ANSWER,
    )
    assert ExtractorType.GRAPH in classes


@pytest.mark.asyncio
async def test_durable_strict_extraction_retries_an_undecided_result(monkeypatch):
    from core.memory.extractors import identity

    async def timed_out(*_args, **_kwargs):
        return None

    monkeypatch.setattr(identity, "extract", timed_out)
    with pytest.raises(RuntimeError, match="identity extractor returned no decision"):
        await run_extractors_with_timeout(
            {ExtractorType.IDENTITY},
            "请记住我叫小明",
            "好的，我会记住。",
            MemoryContext(user_id="u1", write_enabled=True),
            timeout_s=1,
            strict=True,
        )
