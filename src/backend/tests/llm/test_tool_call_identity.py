"""供应商给的 tool_call id 不可信时，身份在入口处补全（core/models/chat/tool_call_identity）。

下游一律按 id 认人：一个空 id 或在同一条响应里重复的 id，等于让两次并行调用共用一张卡、
互相覆盖结果。
"""

import asyncio

import pytest
from agentscope.message import ToolCallBlock
from agentscope.model import ChatResponse
from core.models.chat.tool_call_identity import ToolCallIdentity, ToolCallIdentityMixin


def _response(*calls, is_last=True):
    return ChatResponse(
        content=[ToolCallBlock(id=cid, name=name, input="{}") for cid, name in calls],
        is_last=is_last,
    )


def _ids(response):
    return [block.id for block in response.content]


@pytest.mark.parametrize(
    "calls",
    [
        [("call_a", "read_image"), ("call_b", "read_image")],
        [("", "bash"), ("", "read_image")],
        [("", "read_image"), ("", "read_image")],
        [("call_a", "read_image"), ("call_a", "read_image")],
    ],
    ids=["trusted", "empty-two-tools", "empty-same-tool", "reused"],
)
def test_every_call_in_a_response_gets_its_own_id(calls):
    response = _response(*calls)
    ToolCallIdentity("test/model").apply(response)
    ids = _ids(response)
    assert all(ids) and len(set(ids)) == 2
    # The provider's own id survives wherever it is unambiguous.
    seen = set()
    for (given, _), repaired in zip(calls, ids):
        if given and given not in seen:
            assert repaired == given
        seen.add(given)


class _FakeModel:
    provider_id = "acme"
    model = "acme-1"

    def __init__(self, result):
        self._result = result

    async def __call__(self, *args, **kwargs):
        return self._result


class _RepairedModel(ToolCallIdentityMixin, _FakeModel):
    pass


def test_the_mixin_repairs_a_single_response():
    result = asyncio.run(_RepairedModel(_response(("", "bash")))())
    assert _ids(result)[0].startswith("jx-")


@pytest.mark.parametrize("given", ["", "call_a"])
def test_a_call_keeps_one_id_across_every_chunk_of_a_stream(given):
    """增量和最终那条累积响应必须落在同一个 id 上，否则前端会开两张卡。"""

    async def _stream():
        yield _response((given, "bash"), is_last=False)
        yield _response((given, "bash"))

    async def _drain():
        return [_ids(chunk) async for chunk in await _RepairedModel(_stream())()]

    delta, final = asyncio.run(_drain())
    assert delta == final
    assert delta == [given] if given else delta[0].startswith("jx-")
