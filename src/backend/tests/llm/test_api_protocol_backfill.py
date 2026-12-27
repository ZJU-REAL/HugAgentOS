"""启动补齐：只补没记录过的在用对话上游，探不出来就不写、下次启动再试。"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from core.models import api_protocol_backfill as backfill
from core.models import reasoning_fields
from core.models import repository as model_repository
from core.models import thinking_off
from core.models.constants import PROTOCOL_CHAT, PROTOCOL_RESPONSES
from core.models.providers import protocol_probe
from tests.db_support import share_factory

CHAT = {"api_protocol": PROTOCOL_CHAT}


def _provider(pid, **kw):
    return SimpleNamespace(
        **{
            "provider_id": pid,
            "provider_type": "chat",
            "is_active": True,
            "provider": "openai_compatible",
            "model_name": f"model-{pid}",
            "base_url": "http://up.test/v1",
            "api_key": "k",
            "extra_config": {},
            **kw,
        }
    )


@pytest.fixture
def harness(monkeypatch):
    """``verdicts`` maps a model name to what its probe concludes (an exception is raised)."""
    state = SimpleNamespace(rows=[], writes={}, probed=[], verdicts={})

    share_factory(monkeypatch, nullcontext)
    monkeypatch.setattr(model_repository, "list_providers", lambda db: state.rows)
    monkeypatch.setattr(
        model_repository, "get_provider",
        lambda db, pid, lock=False: next((row for row in state.rows if row.provider_id == pid), None),
    )
    monkeypatch.setattr(
        model_repository,
        "update_provider",
        lambda db, pid, extra_config: state.writes.update({pid: extra_config}),
    )

    def verdict(model_name):
        state.probed.append(model_name)
        outcome = state.verdicts.get(model_name)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def protocol(*, base_url, api_key, model_name, timeout=15):
        found = verdict(model_name)
        return protocol_probe.ProtocolProbeResult(protocol=found or "", status_code=400 if found else 0)

    async def field(*, model_name, **_kw):
        return verdict(model_name)

    async def control(endpoint, **_kw):
        return verdict(endpoint.model_name)

    monkeypatch.setattr(protocol_probe, "detect_api_protocol", protocol)
    monkeypatch.setattr(reasoning_fields, "probe_chat_reasoning_field", field)
    monkeypatch.setattr(thinking_off, "probe_thinking_off", control)
    return state


@pytest.mark.asyncio
async def test_protocol_is_recorded_only_where_it_was_probed(harness):
    harness.rows = [
        _provider("new", extra_config={"context_length": 262144}),
        _provider("down"),
        _provider("unclear"),
        _provider("chosen", extra_config=dict(CHAT)),  # an operator's explicit choice
        _provider("embed", provider_type="embedding"),
        _provider("off", is_active=False),
        _provider("azure", provider="azure_openai"),
        _provider("claude", provider="anthropic"),
    ]
    harness.verdicts = {"model-new": PROTOCOL_RESPONSES, "model-down": RuntimeError("down")}

    assert await backfill.backfill_missing_api_protocol() == 1

    assert harness.probed == ["model-new", "model-down", "model-unclear"]
    assert list(harness.writes) == ["new"]
    saved = harness.writes["new"]
    assert (saved["api_protocol"], saved["api_protocol_source"]) == (PROTOCOL_RESPONSES, "probe")
    assert saved["context_length"] == 262144


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "run,key,value,recorded",
    [
        (backfill.backfill_missing_reasoning_field, "reasoning_field", "reasoning", ""),
        (backfill.backfill_missing_thinking_off, "thinking_off", "no_think_prompt", "not_thinking"),
    ],
)
async def test_thinking_facts_are_settled_for_unrecorded_rows(harness, run, key, value, recorded):
    harness.rows = [
        _provider("new", extra_config=dict(CHAT)),
        _provider("done", extra_config={**CHAT, key: recorded}),
        _provider("unclear", extra_config=dict(CHAT)),
    ]
    harness.verdicts = {"model-new": value}

    assert await run() == 1
    assert sorted(harness.probed) == ["model-new", "model-unclear"]
    assert harness.writes == {"new": {**CHAT, key: value}}


@pytest.mark.asyncio
async def test_what_an_administrator_saved_during_the_probe_wins(harness, monkeypatch):
    """The probes take seconds; the provider is read again before the finding is added."""
    edited, moved, chosen = _provider("edited", extra_config={"temperature": 1}), _provider("moved"), _provider("chosen")
    harness.rows = [edited, moved, chosen]
    probe = protocol_probe.detect_api_protocol
    harness.verdicts = {f"model-{name}": PROTOCOL_RESPONSES for name in ("edited", "moved", "chosen")}

    async def slow_probe(**kwargs):
        edited.extra_config = {"temperature": 0, "context_length": 9}
        moved.base_url = "http://elsewhere.test/v1"
        chosen.extra_config = dict(CHAT)
        return await probe(**kwargs)

    monkeypatch.setattr(protocol_probe, "detect_api_protocol", slow_probe)
    assert await backfill.backfill_missing_api_protocol() == 1
    assert set(harness.writes) == {"edited"}
    written = harness.writes["edited"]
    assert (written["temperature"], written["context_length"], written["api_protocol"]) == (0, 9, PROTOCOL_RESPONSES)
