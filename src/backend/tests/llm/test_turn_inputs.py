"""A turn's assemblies share the inputs the first one loaded."""

from __future__ import annotations

import asyncio
import logging
import threading

from core.capabilities.plugins.runtime.models import StickyPluginCapabilities
from core.llm.factory.models import RequiredCapabilities, StickyCapabilities
from core.llm.factory.request import AgentRequest
from core.llm.factory.selection import entry_policy as entry_phase
from core.llm.factory.selection import sticky_capabilities as sticky_phase
from core.llm.factory.turn_inputs import TurnInputs
from core.llm.runtime.session_capabilities import SessionActivatedCapabilities


def test_once_loads_each_key_once_across_threads():
    inputs = TurnInputs()
    calls = []
    gate = threading.Event()

    def load():
        calls.append(1)
        gate.wait(1)
        return {"value": 1}

    results = []
    threads = [
        threading.Thread(target=lambda: results.append(inputs.once("k", load))) for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    gate.set()
    for thread in threads:
        thread.join()
    assert calls == [1]
    assert all(result is results[0] for result in results)


def test_a_failed_load_is_retried():
    inputs = TurnInputs()
    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("db hiccup")
        return "ok"

    try:
        inputs.once("k", flaky)
    except RuntimeError:
        pass
    assert inputs.once("k", flaky) == "ok"
    assert len(attempts) == 2


def _sticky_request():
    return AgentRequest(current_user_id="owner", chat_id="chat-1", enabled_skill_ids=["base"], enabled_mcp_ids=[])


async def _run_sticky(request, inputs):
    (sticky,) = await sticky_phase.sticky_capabilities(
        request,
        inputs,
        _elapsed=lambda: "",
        _eval_scope=None,
        _log=logging.getLogger(__name__),
        _mode_manual_invoke=False,
        _note_unavailable=lambda message: None,
        required=RequiredCapabilities(),
        sticky=StickyCapabilities(),
    )
    return sticky


def test_rebuilding_for_another_mode_reuses_the_sticky_resolution(monkeypatch):
    calls = {"plugins": 0, "direct": 0}

    def plugins(*, user_id, chat_id, load_extra_data, load_installations):
        calls["plugins"] += 1
        return StickyPluginCapabilities(install_ids=["inst"], skill_ids=["plugin-skill"])

    def direct(*, user_id, chat_id, load_extra_data):
        calls["direct"] += 1
        return SessionActivatedCapabilities(skill_ids=["direct-skill"])

    monkeypatch.setattr(sticky_phase, "has_run_capabilities", lambda: False)
    monkeypatch.setattr(
        "core.capabilities.plugins.runtime.resolve_sticky_plugin_capabilities", plugins
    )
    monkeypatch.setattr(
        "core.llm.runtime.session_capabilities.resolve_session_activated_capabilities", direct
    )
    inputs = TurnInputs()

    async def turn():
        first = await _run_sticky(_sticky_request(), inputs)
        second_request = _sticky_request()
        second = await _run_sticky(second_request, inputs)  # intent routing changed the mode
        return first, second, second_request

    first, second, second_request = asyncio.run(turn())
    assert calls == {"plugins": 1, "direct": 1}
    assert first.plugin_skill_ids == second.plugin_skill_ids == ["plugin-skill"]
    assert second.direct_skill_ids == ["direct-skill"]
    assert second_request.enabled_skill_ids == ["base", "plugin-skill", "direct-skill"]
    # A separate turn (or a sub-agent's assembly) reads again.
    asyncio.run(_run_sticky(_sticky_request(), TurnInputs()))
    assert calls == {"plugins": 2, "direct": 2}


def test_the_saved_approval_preset_is_read_once_per_turn(monkeypatch):
    reads = []

    def stored(explicit, *, user_id):
        reads.append(explicit)
        return "auto" if explicit is None else explicit

    monkeypatch.setattr("core.sandbox.permissions.approval.resolve_approval_mode", stored)
    inputs = TurnInputs()

    async def assemble_twice():
        modes = []
        for _ in range(2):
            request = AgentRequest(current_user_id="owner")
            await entry_phase.entry_policy(request, inputs)
            modes.append(request.approval_mode)
        explicit = AgentRequest(current_user_id="owner", approval_mode="FULL")
        await entry_phase.entry_policy(explicit, inputs)
        modes.append(explicit.approval_mode)
        return modes

    # An explicit preset is only normalized; it never reads the saved one.
    assert asyncio.run(assemble_twice()) == ["auto", "auto", "full"]
    assert reads == [None]


def test_the_orchestration_profile_is_resolved_once_per_turn(monkeypatch):
    """The runner sizes memory retrieval and the factory narrows the agent from one read."""
    from core.agent_runtime.integrations import memory_budget
    from core.evolution.profiles import agent_profile, profile_selection as profiles
    from core.llm.factory.selection import profile_selection as profile_phase

    loads = []
    governing = agent_profile.builtin_profile()
    governing.memory_budget_ms = 1234

    def load(*, task_type, user_id):
        loads.append((task_type, user_id))
        return governing

    monkeypatch.setattr(profiles, "load_active_profile", load)
    inputs = TurnInputs()

    async def turn():
        budget = await memory_budget.memory_budget_ms({"user_id": "u1", "chat_mode": "chat"}, inputs)
        request = AgentRequest(current_user_id="u1", chat_mode="chat")
        _, profile, _, _ = await profile_phase.profile_selection(
            request,
            inputs,
            _log=logging.getLogger(__name__),
            required=RequiredCapabilities(),
            sticky=StickyCapabilities(),
            skill_ids_for_bindings=[],
        )
        return budget, profile

    budget, profile = asyncio.run(turn())
    assert budget == 1234
    assert profile is governing
    assert loads == [("chat", "u1")]


def test_an_unreadable_profile_leaves_memory_on_the_default_budget(monkeypatch):
    from core.agent_runtime.integrations import memory_budget
    from core.evolution.profiles import profile_selection as profiles

    def broken(**_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(profiles, "load_active_profile", broken)
    assert asyncio.run(memory_budget.memory_budget_ms({"user_id": "u1"}, TurnInputs())) is None


def test_sticky_direct_capabilities_use_the_turns_chat_row(monkeypatch):
    """The chat's extra_data comes from the turn's read, not a query of its own."""
    from core.llm.runtime import session_capabilities

    class _NoQuerySession:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def query(self, *_args, **_kwargs):
            raise AssertionError("ChatSession was queried again")

    resolved = []

    def explicit(db, user_id, *, skill_ids, mcp_ids):
        resolved.append((skill_ids, mcp_ids))
        return skill_ids, mcp_ids, [], []

    monkeypatch.setattr("core.db.engine.SessionLocal", _NoQuerySession)
    monkeypatch.setattr(
        "core.capabilities.catalog.resolver.resolve_explicit_runtime_capabilities", explicit
    )
    inputs = TurnInputs()
    monkeypatch.setattr(
        "core.db.repository.chat.read_chat_extra_data",
        lambda chat_id: {"activated_skill_ids": ["s1"], "activated_mcp_ids": ["m1"]},
    )
    result = session_capabilities.resolve_session_activated_capabilities(
        user_id="u1", chat_id="c1", load_extra_data=lambda: inputs.chat_extra_data("c1")
    )
    assert (result.skill_ids, result.mcp_ids) == (["s1"], ["m1"])
    assert resolved == [(["s1"], ["m1"])]
