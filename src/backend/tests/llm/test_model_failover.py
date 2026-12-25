"""跨供应商故障转移：哪些错误该换一家、什么时候还能换、换完谁在答。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from agentscope.formatter import OpenAIChatFormatter
from core.models import config as mc
from core.models import failover
from core.models.failover import FailoverChatModel, carries_media, provider_is_unusable
from core.models.repository import create_provider
from sqlalchemy.orm import sessionmaker
from tests.llm.conftest import api_status_error as _status


class _Candidate:
    def __init__(self, provider_id: str, behaviour: Any, *, stream: bool = True):
        self.provider_id = provider_id
        self.model = f"model-{provider_id}"
        self.credential = SimpleNamespace(api_key=None)
        self.parameters = SimpleNamespace()
        self.stream = stream
        self.context_size = 32000
        self.formatter = OpenAIChatFormatter()
        self.wire_protocol = "openai_chat"
        self._behaviour = behaviour
        self.calls = 0

    async def _call_api(self, model_name, messages, tools=None, tool_choice=None, **kwargs):
        self.calls += 1
        kind, payload = self._behaviour
        if kind == "raise":
            raise payload
        if kind == "value":
            return payload

        async def _gen():
            for item in payload:
                if isinstance(item, BaseException):
                    raise item
                yield item

        return _gen()


def _build(primary: _Candidate, *fallbacks: _Candidate) -> FailoverChatModel:
    specs = [SimpleNamespace(provider_id=c.provider_id) for c in fallbacks]
    by_pid = {c.provider_id: c for c in fallbacks}
    return FailoverChatModel(primary, specs, lambda spec: by_pid[spec.provider_id])


async def _drain(model: FailoverChatModel) -> list:
    result = await model._call_api("m", [])
    return [item async for item in result] if hasattr(result, "__anext__") else result


def _cfg(pid: str, ctx: int = 32000):
    return SimpleNamespace(provider_id=pid, model_name=f"model-{pid}", context_length=ctx, extra={})


def _msg(*blocks):
    return SimpleNamespace(content=list(blocks))


_IMAGE = {"type": "data", "source": {"media_type": "image/png"}}


@pytest.fixture(autouse=True)
def _no_cooldown_leak():
    failover.clear_cooldowns()
    yield
    failover.clear_cooldowns()


@pytest.mark.parametrize(
    "exc,switches",
    [
        (_status(402), True),
        (_status(401, openai.AuthenticationError), True),
        (_status(403, openai.PermissionDeniedError), True),
        (_status(404, openai.NotFoundError), True),
        (_status(429, openai.RateLimitError), True),
        (_status(500, openai.InternalServerError), True),
        (openai.APIConnectionError(request=httpx.Request("POST", "http://x")), True),
        (_status(400, openai.BadRequestError), False),
        (_status(422, openai.UnprocessableEntityError), False),
    ],
)
def test_only_provider_faults_switch(exc, switches):
    assert provider_is_unusable(exc) is switches


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [("raise", _status(402)), ("stream", [_status(402)])], ids=["raise-402", "stream-dies-before-first-chunk"]
)
async def test_switches_before_the_first_chunk_and_skips_the_dead_provider_while_cooling(failure):
    primary, backup = _Candidate("dead", failure), _Candidate("alive", ("stream", ["hello"]))
    model = _build(primary, backup)
    assert await _drain(model) == ["hello"]
    assert model.provider_id == "alive" and model.model == "model-alive"
    assert await _drain(model) == ["hello"]
    assert (primary.calls, backup.calls) == (1, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "primary_beh,backup_beh,exc_type,expected_backup_calls",
    [
        (("stream", ["首块", _status(500)]), ("stream", ["completely different"]), openai.APIStatusError, 0),
        (("raise", _status(400, openai.BadRequestError)), ("stream", ["never"]), openai.BadRequestError, 0),
        (("raise", _status(402)), ("raise", _status(402)), openai.APIStatusError, 1),
    ],
    ids=["after-first-chunk", "bad-request-no-retry", "last-candidate-surfaces"],
)
async def test_failover_error_propagation(primary_beh, backup_beh, exc_type, expected_backup_calls):
    primary, backup = _Candidate("p1", primary_beh), _Candidate("p2", backup_beh)
    with pytest.raises(exc_type):
        await _drain(_build(primary, backup))
    assert backup.calls == expected_backup_calls


@pytest.mark.asyncio
async def test_all_cooling_still_attempts():
    failover.mark_provider_down("p1")
    failover.mark_provider_down("p2")
    assert await _drain(_build(_Candidate("p1", ("stream", ["served"])), _Candidate("p2", ("stream", ["other"])))) == ["served"]


@pytest.mark.asyncio
async def test_fallback_does_not_leak_into_other_runs():
    primary, backup = _Candidate("p1", ("raise", _status(402))), _Candidate("p2", ("stream", ["x"]))
    backup.context_size, backup.wire_protocol = 8000, "openai_responses"
    model = _build(primary, backup)
    assert await asyncio.create_task(_drain(model)) == ["x"]
    assert (model.context_size, model.provider_id, model.wire_protocol) == (32000, "p1", "openai_chat")


@pytest.mark.asyncio
async def test_with_failover_switches_end_to_end(monkeypatch):
    primary_cfg, backup = _cfg("deepseek"), _Candidate("backup", ("stream", ["接住了"]))
    monkeypatch.setattr("core.models.config.ModelConfigService.get_instance", lambda: SimpleNamespace(resolve_failover_chain=lambda p: [primary_cfg, _cfg("backup")]))
    monkeypatch.setattr("core.models.chat_models.build_model_for_mode", lambda cfg, **kw: backup)
    model = failover.with_failover(_Candidate("deepseek", ("raise", _status(402))), primary_cfg, mode="medium")
    assert isinstance(model, FailoverChatModel) and await _drain(model) == ["接住了"]


@pytest.mark.parametrize("broken", [False, True], ids=["alone-returns-bare", "broken-chain-lookup"])
def test_with_failover_returns_primary_when_no_fallbacks(monkeypatch, broken):
    only = _cfg("solo")

    def _service():
        if broken:
            raise RuntimeError("db down")
        return SimpleNamespace(resolve_failover_chain=lambda p: [only])

    monkeypatch.setattr("core.models.config.ModelConfigService.get_instance", _service)
    primary = _Candidate("solo", ("stream", ["x"]))
    assert failover.with_failover(primary, only, mode="medium") is primary


def test_failover_chain_is_ordered_by_weight_then_context_window(monkeypatch, db_session):
    for pid, weight, ctx in (("small", 1, 32000), ("big", 1, 1000000), ("mid", 1, 128000), ("heavy", 9, 8000)):
        create_provider(
            db_session, display_name=pid, provider_type="chat", base_url=f"http://{pid}/v1",
            api_key="k", model_name=pid, weight=weight, extra_config={"context_length": ctx},
        )
    monkeypatch.setattr(mc, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    chain = mc.ModelConfigService().resolve_failover_chain(None)
    assert [c.model_name for c in chain] == ["heavy", "big", "mid", "small"]


def test_carries_media_sees_uploads_and_tool_results():
    assert carries_media([_msg({"type": "text", "text": "hi"})]) is False
    assert carries_media([_msg(_IMAGE)]) is True
    assert carries_media([_msg({"type": "tool_result", "output": [{"type": "data"}]})]) is True
    assert carries_media([_msg({"type": "tool_result", "output": "done"})]) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "block,sees,answered_by",
    [
        (_IMAGE, {"blind": False, "seeing": True}, "seeing"),
        ({"type": "text", "text": "hi"}, {"blind": False}, "blind"),
        (_IMAGE, {"blind": False}, None),
    ],
    ids=["media-skips-text-only", "text-uses-text-only", "media-fails-on-primary-when-no-vision"],
)
async def test_media_aware_failover(block, sees, answered_by):
    built = {pid: _Candidate(pid, ("value", pid)) for pid in sees}
    specs = [SimpleNamespace(provider_id=pid, extra={"supports_vision": flag}) for pid, flag in sees.items()]
    model = FailoverChatModel(_Candidate("primary", ("raise", _status(402))), specs, lambda spec: built[spec.provider_id])
    if answered_by is None:
        with pytest.raises(openai.APIStatusError):
            await model._call_api("m", [_msg(block)])
    else:
        assert await model._call_api("m", [_msg(block)]) == answered_by
    assert [pid for pid, candidate in built.items() if candidate.calls] == [p for p in [answered_by] if p]
