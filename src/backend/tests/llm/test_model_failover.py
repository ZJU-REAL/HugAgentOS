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


def _build_seeing(primary: _Candidate, *pairs):
    specs = [SimpleNamespace(provider_id=c.provider_id, extra={"supports_vision": sees}) for c, sees in pairs]
    by_pid = {c.provider_id: c for c, _ in pairs}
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
    "exc",
    [
        _status(402),
        _status(401, openai.AuthenticationError),
        _status(403, openai.PermissionDeniedError),
        _status(404, openai.NotFoundError),
        _status(429, openai.RateLimitError),
        _status(500, openai.InternalServerError),
        openai.APIConnectionError(request=httpx.Request("POST", "http://x")),
    ],
)
def test_provider_faults_switch(exc):
    assert provider_is_unusable(exc) is True


@pytest.mark.parametrize("exc", [_status(400, openai.BadRequestError), _status(422, openai.UnprocessableEntityError)])
def test_request_faults_do_not_switch(exc):
    assert provider_is_unusable(exc) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "primary_beh,backup_beh,expected_out",
    [
        (("raise", _status(402)), ("stream", ["hello"]), ["hello"]),
        (("stream", [_status(402)]), ("stream", ["hi"]), ["hi"]),
    ],
    ids=["raise-402", "stream-dies-before-first-chunk"],
)
async def test_switches_to_next_provider_on_pre_chunk_failure(primary_beh, backup_beh, expected_out):
    primary, backup = _Candidate("dead", primary_beh), _Candidate("alive", backup_beh)
    model = _build(primary, backup)
    assert await _drain(model) == expected_out
    assert backup.calls == 1 and model.provider_id == "alive" and model.model == "model-alive"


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
async def test_healthy_primary_never_builds_fallbacks():
    primary, backup, built = _Candidate("p1", ("stream", ["ok"])), _Candidate("p2", ("stream", ["unused"])), []
    model = FailoverChatModel(primary, [SimpleNamespace(provider_id="p2")], lambda spec: built.append(spec.provider_id) or backup)
    assert await _drain(model) == ["ok"] and built == []


@pytest.mark.asyncio
async def test_failed_provider_is_skipped_while_cooling():
    primary, backup = _Candidate("dead", ("raise", _status(402))), _Candidate("alive", ("stream", ["a"]))
    model = _build(primary, backup)
    await _drain(model)
    assert primary.calls == 1
    backup._behaviour = ("stream", ["b"])
    assert await _drain(model) == ["b"] and primary.calls == 1


@pytest.mark.asyncio
async def test_all_cooling_still_attempts():
    failover.mark_provider_down("p1")
    failover.mark_provider_down("p2")
    assert await _drain(_build(_Candidate("p1", ("stream", ["served"])), _Candidate("p2", ("stream", ["other"])))) == ["served"]


@pytest.mark.asyncio
async def test_non_stream_result_passes_through():
    model = _build(_Candidate("p1", ("value", "one-shot"), stream=False), _Candidate("p2", ("value", "unused"), stream=False))
    assert await _drain(model) == "one-shot"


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
    if broken:
        def _boom():
            raise RuntimeError("db down")
        monkeypatch.setattr("core.models.config.ModelConfigService.get_instance", _boom)
    else:
        monkeypatch.setattr("core.models.config.ModelConfigService.get_instance", lambda: SimpleNamespace(resolve_failover_chain=lambda p: [only]))
    primary = _Candidate("solo", ("stream", ["x"]))
    assert failover.with_failover(primary, only, mode="medium") is primary


@pytest.mark.parametrize(
    "specs,expected",
    [
        ([("low", 1, 128000), ("high", 9, 32000), ("mid", 5, 32000)], ["high", "mid", "low"]),
        ([("small", 1, 32000), ("big", 1, 1000000), ("mid", 1, 128000)], ["big", "mid", "small"]),
    ],
    ids=["higher-weight-first", "weight-ties-by-context-window"],
)
def test_failover_chain_ordering(monkeypatch, db_session, specs, expected):
    for pid, weight, ctx in specs:
        create_provider(
            db_session, display_name=pid, provider_type="chat", base_url=f"http://{pid}/v1",
            api_key="k", model_name=pid, weight=weight, extra_config={"context_length": ctx},
        )
    monkeypatch.setattr(mc, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    assert [c.model_name for c in mc.ModelConfigService().resolve_failover_chain(None)] == expected


def test_carries_media_sees_uploads_and_tool_results():
    assert carries_media([_msg({"type": "text", "text": "hi"})]) is False
    assert carries_media([_msg(_IMAGE)]) is True
    assert carries_media([_msg({"type": "tool_result", "output": [{"type": "data"}]})]) is True
    assert carries_media([_msg({"type": "tool_result", "output": "done"})]) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "messages,candidates,expected_out,expect_error",
    [
        ([_msg(_IMAGE)], [("blind", False, "should not be called"), ("seeing", True, "described the picture")], "described the picture", False),
        ([_msg({"type": "text", "text": "hi"})], [("blind", False, "answered")], "answered", False),
        ([_msg(_IMAGE)], [("blind", False, "answered")], None, True),
    ],
    ids=["media-skips-text-only", "text-uses-text-only", "media-fails-on-primary-when-no-vision"],
)
async def test_media_aware_failover(messages, candidates, expected_out, expect_error):
    primary = _Candidate("primary", ("raise", _status(402)))
    built = [(_Candidate(pid, ("value", reply)), sees) for pid, sees, reply in candidates]
    model = _build_seeing(primary, *built)
    if expect_error:
        with pytest.raises(openai.APIStatusError):
            await model._call_api("m", messages)
        assert built[0][0].calls == 0
    else:
        assert await model._call_api("m", messages) == expected_out
        if len(built) > 1:
            assert built[0][0].calls == 0
