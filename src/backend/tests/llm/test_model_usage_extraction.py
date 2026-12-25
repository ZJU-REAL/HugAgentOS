"""用量抽取容忍各家 usage 形状；``model_usage_scope`` 能在别的 Context 里安全收尾。

两次线上事故：AgentScope 的 ``ChatUsage`` 缺字段时抛 ``KeyError``（``getattr`` 默认值兜不住），
曾让每条带 usage 的流在收尾时炸掉；事件循环的终结器在另一个 ``Context`` 里关闭生成器时
``ContextVar.reset`` 抛 ``ValueError``，曾让 run 永远不落终态、SSE 不发 ``[DONE]``。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from core.models.usage import (
    CURRENT_MODEL_USAGE,
    _usage_from_response,
    instrument_model_usage,
    model_usage_scope,
)


class _DictMixinUsage(dict):
    """复刻 AgentScope `DictMixin` 的取值语义。"""

    __setattr__ = dict.__setitem__
    __getattr__ = dict.__getitem__


def _agentscope_response(**usage) -> _DictMixinUsage:
    defaults = {"cache_creation_input_tokens": 0, "cache_input_tokens": 0, "metadata": None}
    payload = _DictMixinUsage({**defaults, **usage}) if usage else None
    return _DictMixinUsage({"content": [], "is_last": True, "usage": payload})


_OPENAI = SimpleNamespace(
    prompt_tokens=90, completion_tokens=7, input_tokens_details=SimpleNamespace(cached_tokens=12)
)


@pytest.mark.parametrize(
    "response,expected",
    [
        (
            _agentscope_response(
                input_tokens=1200,
                output_tokens=340,
                cache_input_tokens=800,
                cache_creation_input_tokens=64,
            ),
            (1200, 340, 800, 64),
        ),
        (SimpleNamespace(usage=_OPENAI), (90, 7, 12, 0)),
        (None, (0, 0, 0, 0)),
        ({"usage": None}, (0, 0, 0, 0)),
    ],
    ids=["agentscope", "openai", "no-response", "no-usage"],
)
def test_usage_is_read_from_every_vendor_shape(response, expected) -> None:
    usage = _usage_from_response(response)

    assert (
        usage.prompt_tokens,
        usage.completion_tokens,
        usage.cache_read_tokens,
        usage.cache_write_tokens,
    ) == expected


class _Recorder:
    def __init__(self) -> None:
        self.attempts: list = []

    def record_attempt(self, attempt):
        self.attempts.append(attempt)
        return attempt


def test_instrumented_stream_survives_agentscope_usage() -> None:
    """带 usage 的流要跑到底，且用量真的记进账本，不能在 finally 里炸掉整条流。"""

    class _Model:
        model = "probe"

        async def _call_api(self, model_name: str, **_kwargs):
            async def _stream():
                yield _agentscope_response()
                yield _agentscope_response(input_tokens=5, output_tokens=6)

            return _stream()

    model = _Model()
    instrument_model_usage(model)
    recorder = _Recorder()

    async def _drain() -> int:
        with model_usage_scope("run-1", recorder):
            stream = await model._call_api("probe")
            return len([item async for item in stream])

    assert asyncio.run(_drain()) == 2
    (attempt,) = recorder.attempts
    assert attempt.status == "success"
    assert (attempt.usage.prompt_tokens, attempt.usage.completion_tokens) == (5, 6)


def test_close_from_another_task_does_not_raise() -> None:
    """``create_task`` 复制当前 Context，正是终结器关闭 async generator 时所处的情形。"""

    async def _stream():
        with model_usage_scope("run-teardown", _Recorder()):
            yield "first"
            yield "second"

    async def _main() -> None:
        gen = _stream()
        assert await gen.asend(None) == "first"
        await asyncio.create_task(gen.aclose())

    asyncio.run(_main())


def test_scope_is_restored_and_body_errors_propagate() -> None:
    with pytest.raises(RuntimeError, match="boom"):
        with model_usage_scope("run-err", _Recorder()):
            assert CURRENT_MODEL_USAGE.get().run_id == "run-err"
            raise RuntimeError("boom")

    assert CURRENT_MODEL_USAGE.get() is None
