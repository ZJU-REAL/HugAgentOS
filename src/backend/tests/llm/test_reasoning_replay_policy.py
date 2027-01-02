"""Reasoning is replayed natively only to the provider, model and protocol that produced it."""

from types import SimpleNamespace

import pytest
from agentscope.message import Msg, TextBlock, ThinkingBlock
from core.models.chat.factory import ReasoningEchoChatFormatter
from core.models.chat.options import ChatModelOptions
from core.models.chat.reasoning_replay import stamp_reasoning_origin
from core.models.providers.registry import get_spec
from core.models.providers.vendor_models import build_native_model

CLAUDE = {"provider": "anthropic", "model": "claude-test", "protocol": "anthropic_messages"}
DEEPSEEK = {"provider": "deepseek", "model": "m", "protocol": "openai_chat"}


def _anthropic():
    return build_native_model(
        get_spec("anthropic"),
        ChatModelOptions(
            model="claude-test",
            temperature=0,
            max_tokens=100,
            timeout=600,
            base_url="",
            api_key="test",
            context_size=10000,
        ),
    ).formatter


def _echo():
    return ReasoningEchoChatFormatter(
        replay_provider="deepseek", replay_model="m", replay_protocol="openai_chat"
    )


async def _wire(formatter, block):
    content = [block, TextBlock(text="answer")]
    return await formatter.format([Msg(name="assistant", role="assistant", content=content)])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make,origin",
    [
        (_anthropic, {}),
        (_anthropic, DEEPSEEK),
        (_anthropic, {**CLAUDE, "model": "other-model"}),
        (_echo, {**DEEPSEEK, "provider": "anthropic"}),
        (_echo, {**DEEPSEEK, "protocol": "anthropic_messages"}),
    ],
)
async def test_unknown_or_foreign_reasoning_never_reaches_the_wire(make, origin):
    block = ThinkingBlock(thinking="old thoughts", signature="foreign-signature", **origin)
    wire = await _wire(make(), block)
    assert "answer" in str(wire)
    for leaked in ("old thoughts", "foreign-signature", "Historical reasoning"):
        assert leaked not in str(wire)
    assert block.type == "thinking"  # the history itself is untouched


@pytest.mark.asyncio
async def test_the_producing_model_gets_its_reasoning_back():
    signed = ThinkingBlock(thinking="reason", signature="original-signature", **CLAUDE)
    assert (await _wire(_anthropic(), signed))[0]["content"][0] == {
        "type": "thinking",
        "thinking": "reason",
        "signature": "original-signature",
    }
    echoed = await _wire(_echo(), ThinkingBlock(thinking="reason", signature="sig", **DEEPSEEK))
    assert echoed[0]["reasoning_content"] == "reason" and "sig" not in str(echoed)


@pytest.mark.asyncio
async def test_same_anthropic_model_missing_signature_fails_explicitly():
    with pytest.raises(ValueError, match="missing its signature"):
        await _wire(_anthropic(), ThinkingBlock(thinking="reason", **CLAUDE))


def test_new_output_is_stamped_for_live_replay():
    block = ThinkingBlock(thinking="reason")
    stamp_reasoning_origin(
        [block], SimpleNamespace(provider_id="deepseek", model="m", wire_protocol="openai_chat")
    )
    assert (block.provider, block.model, block.protocol) == ("deepseek", "m", "openai_chat")
