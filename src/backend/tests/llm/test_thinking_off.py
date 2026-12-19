"""How a model's thinking is turned off is observed once per model, then only read.

Pins four things: what the probe concludes for each kind of endpoint, what each stored
value puts on the wire (auxiliary calls and agent models, both wires), the once-only
first-use settle for rows saved before the probe existed, and the memory extractor's
token headroom, which follows the probed facts.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from core.memory.extractors import _base as memory_base
from core.models import repository as model_repository
from core.models import thinking_off as T
from core.models.api_protocol_backfill import backfill_missing_thinking_off
from core.models.chat_models import build_model_for_mode, make_chat_model
from core.models.completions import single_turn
from core.models.completions.single_turn import Endpoint, build_request, turns
from core.models.config import ResolvedModelConfig
from tests.db_support import share_factory

# conftest turns the first-use probe off for every test; this module tests it.
_REAL_SETTLE = T._settle

CHAT = dict(base_url="http://up.test/v1", api_key="k", model_name="m", api_protocol="chat_completions")
RESPONSES = dict(base_url="http://up.test/v1", api_key="k", model_name="m", api_protocol="responses")


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(T, "_STATE", T._ProcessState())
    monkeypatch.setattr(
        "core.models.context_window.resolve_model_context_window", lambda name: 65536
    )


# ── Probe ────────────────────────────────────────────────────────────────────


def _chat_reply(thinks: bool, *, inline: bool = False, hidden: bool = False) -> dict:
    message = {"role": "assistant", "content": "2"}
    usage = {"prompt_tokens": 5, "completion_tokens": 3}
    if thinks and inline:
        message["content"] = "<think>let me add"
    elif thinks and hidden:
        message["content"] = ""
        usage["completion_tokens_details"] = {"reasoning_tokens": 32}
    elif thinks:
        message = {"role": "assistant", "content": "", "reasoning_content": "let me add"}
    return {"choices": [{"message": message}], "usage": usage}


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
    text = json.dumps(rows[-1], ensure_ascii=False)
    if "/no_think" in text:
        return "no_think_prompt"
    return "not_thinking"


@pytest.fixture
def upstream(monkeypatch):
    """A fake endpoint: ``works`` is the control that stops thinking, ``rejects`` the
    controls refused with 400, ``status`` overrides the reply for one control."""
    state = {
        "works": None,
        "rejects": set(),
        "status": {},
        "down": False,
        "inline": False,
        "hidden": False,
        "seen": [],
        "bodies": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if state["down"]:
            raise httpx.ConnectError("down")
        body = json.loads(request.content)
        control = _control_in(body)
        state["seen"].append(control)
        state["bodies"].append(body)
        if control in state["status"]:
            return httpx.Response(state["status"][control], json={})
        if control in state["rejects"]:
            return httpx.Response(400, json={"error": "unknown field"})
        thinks = state["works"] not in (control, "never_thinks")
        if request.url.path.endswith("/responses"):
            return httpx.Response(200, json=_responses_reply(thinks))
        return httpx.Response(
            200, json=_chat_reply(thinks, inline=state["inline"], hidden=state["hidden"])
        )

    real_client = httpx.AsyncClient

    def client(**kw):
        return real_client(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return state


async def _probe(**endpoint):
    return await T.probe_thinking_off(Endpoint(**(endpoint or CHAT)))


async def test_a_model_that_does_not_think_needs_nothing(upstream):
    upstream["works"] = "never_thinks"

    assert await _probe() == "not_thinking"
    assert upstream["seen"] == ["not_thinking"]
    baseline = upstream["bodies"][0]
    assert baseline["max_tokens"] == 32
    assert "chat_template_kwargs" not in baseline and "enable_thinking" not in baseline


@pytest.mark.parametrize(
    "works",
    [
        "chat_template_kwargs",
        "enable_thinking",
        "reasoning_effort_none",
        "reasoning_effort_minimal",
        "no_think_prompt",
    ],
)
async def test_the_probe_stops_at_the_first_control_that_works(upstream, works):
    upstream["works"] = works
    order = list(T._CANDIDATES)

    assert await _probe() == works
    assert upstream["seen"] == ["not_thinking", *order[: order.index(works) + 1]]


async def test_rejected_controls_are_skipped(upstream):
    upstream["works"] = "reasoning_effort_minimal"
    upstream["rejects"] = {"chat_template_kwargs", "enable_thinking", "reasoning_effort_none"}

    assert await _probe() == "reasoning_effort_minimal"


async def test_nothing_working_is_recorded_as_unavailable(upstream):
    assert await _probe() == "unavailable"
    assert upstream["seen"] == ["not_thinking", *T._CANDIDATES]


@pytest.mark.parametrize("kind", ["inline", "hidden"])
async def test_inline_and_hidden_thinking_count_as_thinking(upstream, kind):
    upstream[kind] = True
    upstream["works"] = "enable_thinking"

    assert await _probe() == "enable_thinking"


def test_an_empty_think_block_is_not_thinking():
    reply = {"choices": [{"message": {"content": "<think>\n\n</think>\n\n2"}}]}

    assert T.reply_thinks(reply, responses=False) is False


@pytest.mark.parametrize(
    "status", [{"not_thinking": 401}, {"not_thinking": 400}, {"chat_template_kwargs": 503}]
)
async def test_auth_server_errors_and_a_refused_baseline_are_inconclusive(upstream, status):
    upstream["status"] = status

    assert await _probe() is None


async def test_an_unreachable_endpoint_is_inconclusive(upstream):
    upstream["down"] = True

    assert await _probe() is None


async def test_responses_endpoints_are_probed_on_their_own_wire(upstream):
    upstream["works"] = "reasoning_effort_none"

    assert await _probe(**RESPONSES) == "reasoning_effort_none"
    effort_request = upstream["bodies"][-1]
    assert effort_request["reasoning"] == {"effort": "none"}
    assert effort_request["max_output_tokens"] == 32
    assert "reasoning_effort" not in effort_request


# ── Runtime: auxiliary calls ─────────────────────────────────────────────────

_CHAT_FIELDS = {
    "chat_template_kwargs": {"chat_template_kwargs": {"enable_thinking": False}},
    "enable_thinking": {"enable_thinking": False},
    "reasoning_effort_none": {"reasoning_effort": "none"},
    "reasoning_effort_minimal": {"reasoning_effort": "minimal"},
    "no_think_prompt": {},
    "not_thinking": {},
    "unavailable": {},
}
_SWITCH_KEYS = ("chat_template_kwargs", "enable_thinking", "reasoning_effort", "reasoning")


@pytest.mark.parametrize("control", sorted(_CHAT_FIELDS))
def test_auxiliary_chat_requests_send_exactly_the_stored_control(control):
    _, _, body = build_request(
        Endpoint(**CHAT, thinking_off=control), turns("问题", "系统"), temperature=0
    )

    assert {k: body[k] for k in _SWITCH_KEYS if k in body} == _CHAT_FIELDS[control]
    user = body["messages"][-1]["content"]
    assert user.startswith("/no_think\n") is (control == "no_think_prompt")
    assert body["messages"][0]["content"] == "系统"


@pytest.mark.parametrize(
    "control,fields",
    [
        ("reasoning_effort_none", {"reasoning": {"effort": "none"}}),
        ("chat_template_kwargs", {"chat_template_kwargs": {"enable_thinking": False}}),
        ("not_thinking", {}),
    ],
)
def test_auxiliary_responses_requests_send_exactly_the_stored_control(control, fields):
    _, _, body = build_request(Endpoint(**RESPONSES, thinking_off=control), turns("问题"), temperature=0)

    assert {k: body[k] for k in _SWITCH_KEYS if k in body} == fields


def test_the_prompt_switch_rides_on_the_responses_input_too():
    _, _, body = build_request(
        Endpoint(**RESPONSES, thinking_off="no_think_prompt"), turns("问题"), temperature=0
    )

    assert body["input"][-1]["content"][0]["text"] == "/no_think\n问题"


def test_unsettled_endpoints_send_what_they_sent_before():
    _, _, chat = build_request(Endpoint(**CHAT), turns("q"), temperature=0)
    _, _, responses = build_request(Endpoint(**RESPONSES), turns("q"), temperature=0)

    assert chat["chat_template_kwargs"] == {"enable_thinking": False}
    assert not any(k in responses for k in _SWITCH_KEYS)


def test_the_stored_value_is_read_from_the_model_row():
    cfg = SimpleNamespace(
        base_url="http://up.test/v1",
        api_key="k",
        model_name="m",
        provider="openai_compatible",
        provider_id="p1",
        extra={"api_protocol": "chat_completions", "thinking_off": "enable_thinking"},
    )
    endpoint = Endpoint.from_resolved(cfg)

    assert (endpoint.provider_id, endpoint.thinking_off) == ("p1", "enable_thinking")
    cfg.extra["thinking_off"] = "something-else"
    assert Endpoint.from_resolved(cfg).thinking_off is None


# ── Runtime: agent models ────────────────────────────────────────────────────


def _resolved(protocol: str, control: str | None) -> ResolvedModelConfig:
    extra = {"api_protocol": protocol}
    if control:
        extra["thinking_off"] = control
    return ResolvedModelConfig(
        base_url="http://up.test/v1",
        api_key="k",
        model_name="m",
        context_length=65536,
        provider="openai_compatible",
        provider_id="p1",
        extra=extra,
    )


@pytest.mark.parametrize("control", sorted(_CHAT_FIELDS))
def test_fast_mode_translates_to_the_stored_control_on_chat(control):
    model = build_model_for_mode(_resolved("chat_completions", control), mode="fast")

    assert model._extra_body == _CHAT_FIELDS[control]
    assert model._thinking_off_prompt is (control == "no_think_prompt")


@pytest.mark.parametrize(
    "control,fields,effort",
    [
        ("reasoning_effort_none", {"reasoning": {"effort": "none"}}, None),
        ("enable_thinking", {"enable_thinking": False}, None),
        ("not_thinking", {}, None),
    ],
)
def test_fast_mode_translates_to_the_stored_control_on_responses(control, fields, effort):
    model = build_model_for_mode(_resolved("responses", control), mode="fast")

    assert model._extra_body == fields
    assert model._reasoning_effort is effort


def test_thinking_on_is_untouched_by_the_stored_control():
    model = build_model_for_mode(_resolved("chat_completions", "enable_thinking"), mode="medium")

    assert model._extra_body == {"chat_template_kwargs": {"enable_thinking": True}}
    assert model._thinking_off_prompt is False


def test_an_unsettled_model_keeps_the_template_switch():
    model = build_model_for_mode(_resolved("chat_completions", None), mode="fast")

    assert model._extra_body == {"chat_template_kwargs": {"enable_thinking": False}}


async def test_the_prompt_switch_is_applied_to_the_latest_user_message(monkeypatch):
    model = make_chat_model(
        model="m",
        temperature=0,
        max_tokens=None,
        timeout=600,
        base_url="http://up.test/v1",
        api_key="k",
        disable_thinking=True,
        thinking_off="no_think_prompt",
        context_size=65536,
        api_protocol="chat_completions",
    )
    sent = {}

    async def create(**kwargs):
        sent.update(kwargs)
        raise RuntimeError("stop")

    monkeypatch.setattr(model.client.chat.completions, "create", create)
    from agentscope.message import Msg, TextBlock

    with pytest.raises(Exception):
        await model._call_api(
            "m",
            [
                Msg(name="u", role="user", content=[TextBlock(type="text", text="早先")]),
                Msg(name="a", role="assistant", content=[TextBlock(type="text", text="好")]),
                Msg(name="u", role="user", content=[TextBlock(type="text", text="现在")]),
            ],
        )
    texts = [json.dumps(row["content"], ensure_ascii=False) for row in sent["messages"]]
    assert "/no_think" in texts[-1]
    assert not any("/no_think" in text for text in texts[:-1])


def test_kb_description_turns_thinking_off_through_the_summarizer(monkeypatch):
    from core.models import chat_models

    monkeypatch.setattr(
        chat_models, "_resolve_or_dummy", lambda role: _resolved("chat_completions", "enable_thinking")
    )

    model = chat_models.get_summarize_model(disable_thinking=True)

    assert model._extra_body == {"enable_thinking": False}


# ── First use: rows saved before the probe existed ───────────────────────────


@pytest.fixture
def first_use(monkeypatch):
    monkeypatch.setattr(T, "_settle", _REAL_SETTLE)
    state = {"control": "enable_thinking", "probed": 0, "rows": {}, "writes": []}

    async def probe(endpoint, **_kw):
        state["probed"] += 1
        await asyncio.sleep(0)
        return state["control"]

    monkeypatch.setattr(T, "probe_thinking_off", probe)

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def close(self):
            pass

    share_factory(monkeypatch, _Session)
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

    settled = await asyncio.gather(*(T.settle_endpoint(endpoint) for _ in range(3)))
    again = await T.settle_endpoint(endpoint)

    assert {e.thinking_off for e in settled} == {"enable_thinking"}
    assert again.thinking_off == "enable_thinking"
    assert first_use["probed"] == 1
    assert first_use["writes"] == [
        ("p1", {"extra_config": {"api_protocol": "chat_completions", "thinking_off": "enable_thinking"}})
    ]


async def test_first_use_does_not_overwrite_a_changed_row(first_use):
    first_use["rows"]["p1"].model_name = "renamed"

    settled = await T.settle_endpoint(Endpoint(**CHAT, provider_id="p1"))

    assert settled.thinking_off == "enable_thinking"  # this process still uses what it saw
    assert first_use["writes"] == []


async def test_an_inconclusive_first_use_writes_nothing_and_waits_before_retrying(first_use):
    first_use["control"] = None
    endpoint = Endpoint(**CHAT, provider_id="p1")

    assert (await T.settle_endpoint(endpoint)).thinking_off is None
    assert (await T.settle_endpoint(endpoint)).thinking_off is None
    assert first_use["probed"] == 1
    assert first_use["writes"] == []


async def test_a_recorded_control_is_never_probed(first_use):
    endpoint = Endpoint(**CHAT, provider_id="p1", thinking_off="not_thinking")

    assert await T.settle_endpoint(endpoint) is endpoint
    assert first_use["probed"] == 0


async def test_a_slow_first_use_probe_does_not_hold_the_call(first_use, monkeypatch):
    release = asyncio.Event()

    async def slow_probe(endpoint, **_kw):
        await release.wait()
        return "enable_thinking"

    monkeypatch.setattr(T, "probe_thinking_off", slow_probe)
    endpoint = Endpoint(**CHAT, provider_id="p1")

    assert (await T.settle_endpoint(endpoint, wait_s=0.01)).thinking_off is None
    release.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert (await T.settle_endpoint(endpoint)).thinking_off == "enable_thinking"


async def test_auxiliary_completion_settles_before_sending(first_use, monkeypatch):
    sent = []

    class _Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            sent.append(json)
            return httpx.Response(200, json=_chat_reply(False))

    monkeypatch.setattr(single_turn.httpx, "AsyncClient", _Client)

    result = await single_turn.complete(Endpoint(**CHAT, provider_id="p1"), "q", temperature=0)

    assert result.text == "2"
    assert sent[0]["enable_thinking"] is False
    assert "chat_template_kwargs" not in sent[0]


async def test_a_fast_build_settles_in_the_background(first_use):
    model = build_model_for_mode(_resolved("chat_completions", None), mode="fast")
    assert model._extra_body == {"chat_template_kwargs": {"enable_thinking": False}}
    for _ in range(5):
        await asyncio.sleep(0)

    later = build_model_for_mode(_resolved("chat_completions", None), mode="fast")

    assert first_use["probed"] == 1
    assert later._extra_body == {"enable_thinking": False}


# ── Save time and startup backfill ───────────────────────────────────────────


async def test_autofill_records_and_keeps_the_control(monkeypatch):
    calls = []

    async def probe(endpoint, **_kw):
        calls.append(endpoint.api_protocol)
        return "chat_template_kwargs"

    monkeypatch.setattr(T, "probe_thinking_off", probe)
    extra = {"api_protocol": "responses"}
    facts = dict(provider="openai_compatible", base_url="http://up.test/v1", api_key="k", model_name="m")

    assert await T.autofill_thinking_off(extra=extra, **facts) is True
    assert extra["thinking_off"] == "chat_template_kwargs"
    assert await T.autofill_thinking_off(extra=extra, **facts) is False
    assert calls == ["responses"]


@pytest.mark.parametrize("provider", ["anthropic", "azure_openai"])
async def test_autofill_skips_endpoints_that_take_no_such_switch(monkeypatch, provider):
    async def probe(endpoint, **_kw):
        raise AssertionError("must not probe")

    monkeypatch.setattr(T, "probe_thinking_off", probe)
    extra = {}

    assert (
        await T.autofill_thinking_off(
            provider=provider, base_url="http://up.test/v1", api_key="k", model_name="m", extra=extra
        )
        is False
    )
    assert extra == {}


async def test_backfill_settles_unrecorded_chat_rows(monkeypatch):
    rows = [
        SimpleNamespace(
            provider_id=pid,
            provider_type="chat",
            is_active=True,
            provider="openai_compatible",
            model_name=f"model-{pid}",
            base_url="http://up.test/v1",
            api_key="k",
            extra_config=extra,
        )
        for pid, extra in [
            ("new", {"api_protocol": "chat_completions"}),
            ("done", {"api_protocol": "chat_completions", "thinking_off": "not_thinking"}),
            ("unknown", {"api_protocol": "chat_completions"}),
        ]
    ]
    writes, probed = [], []

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    share_factory(monkeypatch, _Session)
    monkeypatch.setattr(model_repository, "list_providers", lambda db: rows)
    monkeypatch.setattr(
        model_repository, "update_provider", lambda db, pid, **fields: writes.append((pid, fields))
    )

    async def probe(endpoint, **_kw):
        probed.append(endpoint.model_name)
        return None if endpoint.model_name == "model-unknown" else "no_think_prompt"

    monkeypatch.setattr(T, "probe_thinking_off", probe)

    assert await backfill_missing_thinking_off() == 1
    assert sorted(probed) == ["model-new", "model-unknown"]
    assert writes == [
        ("new", {"extra_config": {"api_protocol": "chat_completions", "thinking_off": "no_think_prompt"}})
    ]


# ── Memory extraction ────────────────────────────────────────────────────────


@pytest.fixture
def memory(monkeypatch):
    state = {"extra": {}, "endpoint": Endpoint(**CHAT, provider_id="mem"), "sent": [], "message": None}

    class _Completions:
        async def create(self, **kwargs):
            state["sent"].append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(message=state["message"])])

    client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    monkeypatch.setattr(memory_base, "_STATE", memory_base.BaseState())
    memory_base.process_state().client = client
    memory_base.process_state().model_name = "m"
    memory_base.process_state().client_identity_key = ("http://up.test/v1", "k")

    def resolve():
        endpoint = state["endpoint"]
        return (
            Endpoint(**{**endpoint.__dict__, "thinking_off": T.stored_control(state["extra"])}),
            state["extra"],
        )

    monkeypatch.setattr(memory_base, "_resolve_memory_model", resolve)
    state["message"] = SimpleNamespace(content='{"facts": []}')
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


async def test_memory_settles_an_unprobed_model_before_sizing(memory, monkeypatch):
    monkeypatch.setattr(T, "_settle", _REAL_SETTLE)

    async def probe(endpoint, **_kw):
        return "not_thinking"

    async def persist(*a, **kw):
        return False

    monkeypatch.setattr(T, "probe_thinking_off", probe)
    monkeypatch.setattr("core.db.threads.run_in_session", persist)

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
