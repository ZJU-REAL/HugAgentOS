"""Provider-aware reasoning replay without mutating stored history."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from agentscope.message import ContentBlock, Msg, ThinkingBlock

if TYPE_CHECKING:
    from agentscope.formatter import FormatterBase as _MixinBase
else:
    from pydantic import BaseModel as _MixinBase


class ReasoningReplayMixin(_MixinBase):
    """Filter foreign ThinkingBlocks out of replay without overriding formatter defaults."""

    replay_provider: str = ""
    replay_model: str = ""
    replay_protocol: str = ""

    def prepare_replay(self, msgs: list[Msg]) -> list[Msg]:
        if not self.replay_provider:
            return msgs
        out = []
        for msg in msgs:
            blocks: list[ContentBlock] = []
            for block in msg.content:
                if not isinstance(block, ThinkingBlock):
                    blocks.append(block)
                    continue
                protocol = str(getattr(block, "protocol", "") or "")
                compatible = (
                    str(getattr(block, "provider", "") or "") == self.replay_provider
                    and str(getattr(block, "model", "") or "") == self.replay_model
                    and (not protocol or protocol == self.replay_protocol)
                )
                if compatible:
                    if self.replay_protocol == "anthropic_messages" and not getattr(
                        block, "signature", None
                    ):
                        raise ValueError(
                            "Anthropic reasoning from the current model is missing its signature"
                        )
                    blocks.append(block)
                # Foreign or unknown reasoning stays in stored/display history.
                # Promoting it to assistant text makes private reasoning appear
                # to be a previous answer and invites the next model to repeat it.
            if not blocks:
                continue
            # Nothing withheld: the stored message already is the replay.
            withheld = len(blocks) != len(msg.content)
            out.append(msg.model_copy(update={"content": blocks}) if withheld else msg)
        return out

    async def format(self, msgs: list[Msg]) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], await super().format(self.prepare_replay(msgs)))  # type: ignore[safe-super]


def stamp_reasoning_origin(content: Any, model: Any) -> None:
    """Stamp newly completed ThinkingBlocks with their originating model metadata."""
    provider = str(getattr(model, "provider_id", "") or "")
    model_name = str(getattr(model, "model", "") or "")
    protocol = str(getattr(model, "wire_protocol", "") or "")
    for block in content or []:
        if isinstance(block, ThinkingBlock):
            setattr(block, "provider", provider)
            setattr(block, "model", model_name)
            setattr(block, "protocol", protocol)
