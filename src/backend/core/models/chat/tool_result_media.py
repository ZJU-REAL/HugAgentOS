"""Inline tool-result media without writing to host disk; surface explicit notices when unsupported."""

from __future__ import annotations

import logging
from fnmatch import fnmatch
from typing import TYPE_CHECKING, List

from agentscope.message import DataBlock, TextBlock

if TYPE_CHECKING:
    from agentscope.formatter import FormatterBase as _MixinBase
else:
    from pydantic import BaseModel as _MixinBase

logger = logging.getLogger(__name__)


def _undeliverable_notice(media_type: str, patterns: list[str]) -> str:
    return (
        f"<media-undeliverable>本次工具结果里有一份 {media_type} 媒体未能送达："
        f"当前线路只接受 {'、'.join(patterns) if patterns else '纯文本'}。"
        "这是一次失败回执，不是媒体内容——不要据此推断该媒体里有什么，"
        "也不要假装已经看过它。请改用其它方式获取所需信息，或如实说明这次没能看到。"
        "</media-undeliverable>"
    )


class NoDiskToolMediaMixin(_MixinBase):
    """Keep tool-result media inline and never persist it to the host filesystem."""

    def convert_tool_result_to_string(
        self,
        output: str | List[TextBlock | DataBlock],
    ) -> tuple[str, list[TextBlock | DataBlock]]:
        if isinstance(output, str):
            return output, []
        textual: list[str] = []
        media: list[TextBlock | DataBlock] = []
        for block in output:
            if isinstance(block, TextBlock):
                textual.append(block.text)
            elif isinstance(block, DataBlock):
                if self._is_sendable(block):
                    media.append(block)
                else:
                    textual.append(
                        _undeliverable_notice(
                            block.source.media_type, self.supported_input_media_types
                        )
                    )
        return "\n".join(textual), media

    def _is_sendable(self, block: DataBlock) -> bool:
        media_type, patterns = block.source.media_type, self.supported_input_media_types
        if any(fnmatch(media_type, pattern) for pattern in patterns):
            return True
        logger.error(
            "[tool-media] %s 收不下 %s（线路支持 %s）；已如实回执给模型。工具本不该在这个模型上返回该媒体，请检查能力判定。",
            type(self).__name__,
            media_type,
            patterns or "纯文本",
        )
        return False
