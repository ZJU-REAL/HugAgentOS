"""How a model's thinking is turned off is observed once per model, then only read."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace

import httpx
import pytest
from agentscope.message import Msg, TextBlock

from core.memory import llm as memory_base
from core.models import repository as model_repository
from core.models.constants import THINKING_OFF_CANDIDATES
from core.models.probing import thinking_off as P
from core.models.probing.target import ProbeTarget
from core.models.thinking import thinking_off as T
from core.models.chat.factory import build_model_for_mode
from core.models.completions import single_turn
from core.models.completions.endpoint import Endpoint, build_request, turns
from core.models.config import ResolvedModelConfig
from tests.db_support import share_factory

# conftest turns the first-use probe off for every test; this module tests it.
_REAL_SETTLE = P._settle

CHAT = dict(base_url="http://up.test/v1", api_key="k", model_name="m", api_protocol="chat_completions")
RESPONSES = dict(base_url="http://up.test/v1", api_key="k", model_name="m", api_protocol="responses")


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    for module in (T, P):
        monkeypatch.setattr(module, "_STATE", module._ProcessState())
    monkeypatch.setattr(
        "core.models.context_window.resolve_model_context_window", lambda name: 65536
    )


# ── Probe ────────────────────────────────────────────────────────────────────


def _chat_reply(thinking: str) -> dict:
    usage = {"prompt_tokens": 5, "completion_tokens": 3}
    if thinking == "hidden":
        usage["completion_tokens_details"] = {"reasoning_tokens": 32}
    message = {
        "": {"content": "2"},
        "inline": {"content": "<think>let me add"},
        "empty block": {"content": "<think>\n\n</think>\n\n2"},
        "hidden": {"content": ""},
        "field": {"content": "", "reasoning_content": "let me add"},
    }[thinking]
    return {"choices": [{"message": {"role": "assistant", **message}}], "usage": usage}


def _responses_reply(thinks: bool) -> dict:
    output = [{"type": "message", "content": [{"type": "output_text", "text": "2"}]}]
    if thinks:
        output.insert(0, {"type": "reasoning", "summary": [{"type": "summary_text", "text": "add"}]})
    return {"output": output}


def _control_in(body: dict) -> str:
    """Which candidate a probe request carries (``not_thinking`` for the baseline)."""
    if body.get("chat_template_kwargs") == {"enable_thinking": False}:
        return "chat_template_kwargs"
    if body.get("enable_thinking") is False:
        return "enable_thinking"
    effort = body.get("reasoning_effort") or (body.get("reasoning") or {}).get("effort")
    if effort:
        return f"reasoning_effort_{effort}"
    rows = body.get("messages") or body.get("input") or []
    prompt = json.dumps(rows[-1], ensure_ascii=False)
    return "no_think_prompt" if "/no_think" in prompt else "not_thinking"


@pytest.fixture
def upstream(mock_httpx_transport):
    """A fake endpoint: ``works`` is the control that stops thinking, ``shape`` how thinking
    shows in a chat reply, ``status`` overrides the reply for one control."""
    state = {"works": None, "status": {}, "down": False, "shape": "field", "seen": [], "bodies": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["down"]:
            raise httpx.ConnectError("down")
        body = json.loads(request.content)
        control = _control_in(body)
        state["seen"].append(control)
        state["bodies"].append(body)
        if control in state["status"]:
            return httpx.Response(state["status"][control], json={})
        thinks = state["works"] not in (control, "never_thinks")
        if request.url.path.endswith("/responses"):
            return httpx.Response(200, json=_responses_reply(thinks))
        return httpx.Response(200, json=_chat_reply(state["shape"] if thinks else ""))

    mock_httpx_transport(handler)
    return state


async def _probe(**endpoint):
    return await P.probe_thinking_off(Endpoint(**(endpoint or CHAT)))


async def test_a_model_that_does_not_think_needs_nothing(upstream):
    upstream["works"] = "never_thinks"

    assert await _probe() == "not_thinking"
    (baseline,) = upstream["bodies"]
    assert baseline["max_tokens"] == 32
    assert "chat_template_kwargs" not in baseline and "enable_thinking" not in baseline


@pytest.mark.parametrize("works", [*THINKING_OFF_CANDIDATES, None])
async def test_the_probe_stops_at_the_first_control_that_works(upstream, works):
    """``None``: nothing works, which is recorded as such after every candidate was tried."""
    upstream["works"] = works
    order = list(THINKING_OFF_CANDIDATES)

    assert await _probe() == (works or "unavailable")
    tried = order[: order.index(works) + 1] if works else order
    assert upstream["seen"] == ["not_thinking", *tried]


@pytest.mark.parametrize(
    "setup,expected",
    [
        ({"status": {"chat_template_kwargs": 400}}, "enable_thinking"),
        # Thinking inlined in the answer or visible only in the usage still counts.
        ({"shape": "inline"}, "enable_thinking"),
        ({"shape": "hidden"}, "enable_thinking"),
        ({"shape": "empty block"}, "not_thinking"),
        # Auth, server errors, a refused baseline and an unreachable endpoint prove nothing.
        ({"status": {"not_thinking": 401}}, None),
        ({"status": {"not_thinking": 400}}, None),
        ({"status": {"chat_template_kwargs": 503}}, None),
        ({"down": True}, None),
    ],
)
async def test_what_the_probe_concludes_from_awkward_replies(upstream, setup, expected):
    upstream.update(works="enable_thinking", **setup)

    assert await _probe() == expected


async def test_responses_endpoints_are_probed_on_their_own_wire(upstream):
    upstream["works"] = "reasoning_effort_none"

    assert await _probe(**RESPONSES) == "reasoning_effort_none"
    effort_request = upstream["bodies"][-1]
    assert effort_request["reasoning"] == {"effort": "none"}
    assert effort_request["max_output_tokens"] == 32
    assert "reasoning_effort" not in effort_request


# ── Runtime: auxiliary calls ─────────────────────────────────────────────────

_TEMPLATE = {"chat_template_kwargs": {"enable_thinking": False}}
_WIRE_FIELDS = [
    (CHAT, "chat_template_kwargs", _TEMPLATE),
    (CHAT, "enable_thinking", {"enable_thinking": False}),
    (CHAT, "reasoning_effort_none", {"reasoning_effort": "none"}),
    (CHAT, "reasoning_effort_minimal", {"reasoning_effort": "minimal"}),
    (CHAT, "no_think_prompt", {}),
    (CHAT, "not_thinking", {}),
    (CHAT, "unavailable", {}),
    (CHAT, None, _TEMPLATE),  # nothing recorded yet: the switch sent before the probe existed
    (RESPONSES, "reasoning_effort_none", {"reasoning": {"effort": "none"}}),
    (RESPONSES, "enable_thinking", {"enable_thinking": False}),
    (RESPONSES, "no_think_prompt", {}),
    (RESPONSES, "not_thinking", {}),
]
_SWITCH_KEYS = ("chat_template_kwargs", "enable_thinking", "reasoning_effort", "reasoning")


def _resolved(protocol: str, control: str | None) -> ResolvedModelConfig:
    return ResolvedModelConfig(
        base_url="http://up.test/v1",
        api_key="k",
        model_name="m",
        context_length=65536,
        provider="openai_compatible",
        provider_id="p1",
        extra={"api_protocol": protocol, **({"thinking_off": control} if control else {})},
    )


@pytest.mark.parametrize("wire,control,fields", _WIRE_FIELDS)
def test_the_stored_control_is_exactly_what_is_sent(wire, control, fields):
    cfg = _resolved(wire["api_protocol"], control)
    prompt_switch = control == "no_think_prompt"

    # Auxiliary calls.
    endpoint = Endpoint.from_resolved(cfg)
    assert (endpoint.provider_id, endpoint.thinking_off) == ("p1", control)
    _, _, body = build_request(endpoint, turns("问题", "系统"), temperature=0)
    assert {k: body[k] for k in _SWITCH_KEYS if k in body} == fields
    user = (body.get("messages") or body.get("input"))[-1]["content"]
    text = user if isinstance(user, str) else user[0]["text"]
    assert text == ("/no_think\n问题" if prompt_switch else "问题")

    # Agent models in fast mode.
    model = build_model_for_mode(cfg, mode="fast")
    assert model._extra_body == fields
    assert model._thinking_off_prompt is prompt_switch


def test_an_unknown_stored_value_is_ignored():
    assert Endpoint.from_resolved(_resolved("chat_completions", "something-else")).thinking_off is None


def test_thinking_on_is_untouched_by_the_stored_control():
    model = build_model_for_mode(_resolved("chat_completions", "enable_thinking"), mode="medium")

    assert model._extra_body == {"chat_template_kwargs": {"enable_thinking": True}}
    assert model._thinking_off_prompt is False


async def test_the_prompt_switch_is_applied_to_the_latest_user_message(monkeypatch):
    model = build_model_for_mode(_resolved("chat_completions", "no_think_prompt"), mode="fast")
    sent = {}

    async def create(**kwargs):
        sent.update(kwargs)
        raise RuntimeError("stop")

    monkeypatch.setattr(model.client.chat.completions, "create", create)
    history = [("user", "早先"), ("assistant", "好"), ("user", "现在")]
    with pytest.raises(Exception):
        await model._call_api(
            "m", [Msg(name="x", role=role, content=[TextBlock(text=text)]) for role, text in history]
        )
    marked = ["/no_think" in json.dumps(row["content"], ensure_ascii=False) for row in sent["extra_body"]["messages"]]
    assert marked == [False, False, True]


def test_kb_description_turns_thinking_off_through_the_summarizer(monkeypatch):
    from core.models.chat import factory as chat_models

    monkeypatch.setattr(
        chat_models, "_resolve_role", lambda role: _resolved("chat_completions", "enable_thinking")
    )

    model = chat_models.get_summarize_model(disable_thinking=True)

    assert model._extra_body == {"enable_thinking": False}


# ── First use: rows saved before the probe existed ───────────────────────────


@pytest.fixture
def first_use(monkeypatch):
    monkeypatch.setattr(P, "_settle", _REAL_SETTLE)
    state = {"control": "enable_thinking", "probed": 0, "rows": {}, "writes": []}

    async def probe(endpoint, **_kw):
        state["probed"] += 1
        await asyncio.sleep(0)
        return state["control"]

    monkeypatch.setattr(P, "probe_thinking_off", probe)

    share_factory(monkeypatch, nullcontext)
    monkeypatch.setattr(model_repository, "get_provider", lambda db, pid: state["rows"].get(pid))
    monkeypatch.setattr(
        model_repository,
        "update_provider",
        lambda db, pid, **fields: state["writes"].append((pid, fields)),
    )
    state["rows"]["p1"] = SimpleNamespace(
        base_url="http://up.test/v1",
        model_name="m",
        provider="openai_compatible",
        extra_config={"api_protocol": "chat_completions"},
    )
    return state


async def test_first_use_settles_once_and_persists(first_use):
    endpoint = Endpoint(**CHAT, provider_id="p1")

    settled = await asyncio.gather(*(P.settle_endpoint(endpoint) for _ in range(3)))

    assert {e.thinking_off for e in settled} == {"enable_thinking"}
    assert first_use["probed"] == 1
    assert first_use["writes"] == [
        ("p1", {"extra_config": {"api_protocol": "chat_completions", "thinking_off": "enable_thinking"}})
    ]


async def test_first_use_does_not_overwrite_a_changed_row(first_use):
    first_use["rows"]["p1"].model_name = "renamed"

    settled = await P.settle_endpoint(Endpoint(**CHAT, provider_id="p1"))

    assert settled.thinking_off == "enable_thinking"  # this process still uses what it saw
    assert first_use["writes"] == []


async def test_an_inconclusive_first_use_writes_nothing_and_waits_before_retrying(first_use):
    first_use["control"] = None
    endpoint = Endpoint(**CHAT, provider_id="p1")

    assert (await P.settle_endpoint(endpoint)).thinking_off is None
    assert (await P.settle_endpoint(endpoint)).thinking_off is None
    assert first_use["probed"] == 1
    assert first_use["writes"] == []


async def test_a_slow_first_use_probe_does_not_hold_the_call(first_use, monkeypatch):
    release = asyncio.Event()

    async def slow_probe(endpoint, **_kw):
        await release.wait()
        return "enable_thinking"

    monkeypatch.setattr(P, "probe_thinking_off", slow_probe)
    endpoint = Endpoint(**CHAT, provider_id="p1")

    assert (await P.settle_endpoint(endpoint, wait_s=0.01)).thinking_off is None
    release.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert (await P.settle_endpoint(endpoint)).thinking_off == "enable_thinking"


async def test_auxiliary_completion_settles_before_sending(first_use, upstream):
    upstream["works"] = "enable_thinking"

    result = await single_turn.complete(Endpoint(**CHAT, provider_id="p1"), "q", temperature=0)

    assert result.text == "2"
    assert upstream["seen"] == ["enable_thinking"]


async def test_a_fast_build_settles_in_the_background(first_use):
    model = build_model_for_mode(_resolved("chat_completions", None), mode="fast")
    assert model._extra_body == {"chat_template_kwargs": {"enable_thinking": False}}
    for _ in range(5):
        await asyncio.sleep(0)

    later = build_model_for_mode(_resolved("chat_completions", None), mode="fast")

    assert first_use["probed"] == 1
    assert later._extra_body == {"enable_thinking": False}


# ── Save time ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "provider,extra,recorded",
    [
        ("openai_compatible", {"api_protocol": "responses"}, True),
        ("openai_compatible", {"thinking_off": "not_thinking"}, False),
        # These take no such switch.
        ("anthropic", {}, False),
        ("azure_openai", {}, False),
    ],
)
async def test_autofill_probes_only_unrecorded_supported_models(first_use, provider, extra, recorded):
    before = dict(extra)

    wrote = await P.autofill_thinking_off(
        ProbeTarget(provider=provider, base_url="http://up.test/v1", api_key="k", model_name="m", extra=extra)
    )

    assert (wrote, first_use["probed"]) == (recorded, int(recorded))
    assert extra == ({**before, "thinking_off": "enable_thinking"} if recorded else before)


# ── Memory extraction ────────────────────────────────────────────────────────


@pytest.fixture
def memory(monkeypatch):
    state = {"extra": {}, "sent": [], "message": SimpleNamespace(content='{"facts": []}')}

    async def create(**kwargs):
        state["sent"].append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=state["message"])])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(memory_base, "_STATE", memory_base.BaseState())
    monkeypatch.setattr(memory_base, "_build_client", lambda *_args: client)

    def resolve():
        control = T.stored_control(state["extra"])
        return Endpoint(**CHAT, provider_id="mem", thinking_off=control), state["extra"]

    monkeypatch.setattr(memory_base, "resolve_memory_model", resolve)
    return state


@pytest.mark.parametrize(
    "extra,expected",
    [
        ({"thinking_off": "not_thinking"}, 500),
        ({"thinking_off": "chat_template_kwargs"}, 3000),
        ({"thinking_off": "unavailable"}, 3000),
        ({"reasoning_field": ""}, 500),
        ({"reasoning_field": "reasoning_content"}, 3000),
        ({}, 3000),  # nothing probed (and the first-use probe is inconclusive)
    ],
)
async def test_memory_headroom_follows_the_probed_facts(memory, extra, expected):
    memory["extra"] = extra

    await memory_base.run_llm_with_prompt("p", timeout_s=5, max_tokens=500)

    assert memory["sent"][0]["max_tokens"] == expected


async def test_memory_settles_an_unprobed_model_before_sizing(memory, first_use):
    first_use["control"] = "not_thinking"

    await memory_base.run_llm_with_prompt("p", timeout_s=5, max_tokens=500)

    assert memory["sent"][0]["max_tokens"] == 500


@pytest.mark.parametrize(
    "field,expected",
    [("reasoning", '{"from": "reasoning"}'), ("", None), (None, '{"from": "reasoning_content"}')],
)
async def test_memory_reads_thinking_on_the_probed_field(memory, field, expected):
    memory["extra"] = {} if field is None else {"reasoning_field": field}
    memory["message"] = SimpleNamespace(
        content="",
        reasoning_content='{"from": "reasoning_content"}',
        reasoning='{"from": "reasoning"}',
    )

    assert await memory_base.run_llm_with_prompt("p", timeout_s=5) == expected
