"""Reasoning replay copies a stored message only when it withholds part of it."""

from agentscope.message import Msg, TextBlock, ThinkingBlock

from core.models.providers.openai_compat import ReasoningEchoChatFormatter


def _formatter() -> ReasoningEchoChatFormatter:
    return ReasoningEchoChatFormatter(
        replay_provider="p", replay_model="m", replay_protocol="openai_chat"
    )


def _thinking(provider: str) -> ThinkingBlock:
    return ThinkingBlock(thinking="why", provider=provider, model="m", protocol="openai_chat")


def test_untouched_messages_are_replayed_as_stored():
    plain = Msg(name="user", role="user", content=[TextBlock(text="hi")])
    own = Msg(name="assistant", role="assistant", content=[_thinking("p"), TextBlock(text="a")])
    replay = _formatter().prepare_replay([plain, own])
    assert replay[0] is plain and replay[1] is own


def test_withheld_reasoning_copies_and_empty_messages_drop():
    foreign = Msg(name="assistant", role="assistant", content=[_thinking("x"), TextBlock(text="a")])
    only_foreign = Msg(name="assistant", role="assistant", content=[_thinking("x")])
    replay = _formatter().prepare_replay([foreign, only_foreign])
    assert len(replay) == 1
    assert replay[0] is not foreign
    assert [block.type for block in replay[0].content] == ["text"]
    assert [block.type for block in foreign.content] == ["thinking", "text"]
