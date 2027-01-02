"""A run's model is resolved by one owner: assembly and BEFORE_RUN agree, roles are kept.

Drives the real factory phase, the real BEFORE_RUN hook and the real model cache; only the
configuration service and the model constructors are fakes, so the test sees which model a
request would actually be sent to.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.foundation.harness.hooks import HookStage, Invocation
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.construction import model_selection as factory_selection
from core.agent.loop import model_cache
from core.agent.loop.hooks.agentscope_hook_adapter import apply_model_selection, model_selection_input
from core.models import failover
from core.models.chat import factory as chat_models
from core.models.config import ResolvedModelConfig
from core.models.selection_hook import select_model


def _cfg(provider_id: str, model_name: str) -> ResolvedModelConfig:
    return ResolvedModelConfig(
        provider_id=provider_id,
        model_name=model_name,
        base_url="http://model.test",
        api_key="k",
        context_length=8192,
    )


_MAIN = _cfg("main-p", "main-model")
_PLAN = _cfg("plan-p", "plan-model")
_REVIEW = _cfg("review-p", "review-model")
_PICKED = _cfg("picked-p", "picked-model")


@pytest.fixture
def world(monkeypatch):
    from core.models import config as config_module

    built: list[tuple[str, object]] = []

    def build(cfg, *, mode=None, stream=True):
        built.append((cfg.model_name, mode))
        return SimpleNamespace(model=cfg.model_name, mode=mode, context_size=8192)

    monkeypatch.setattr(chat_models, "build_model_for_mode", build)
    monkeypatch.setattr(failover, "with_failover", lambda model, *a, **k: model)

    roles = {"main_agent": _MAIN, "plan_agent": _PLAN, "loop_reviewer": _REVIEW}
    providers = {cfg.provider_id: cfg for cfg in (_MAIN, _PLAN, _REVIEW, _PICKED)}

    class Service:
        version = 7

        @staticmethod
        def get_instance():  # noqa: ANN205
            return _SERVICE

        ensure_current = staticmethod(lambda: None)
        resolve = staticmethod(roles.get)
        resolve_provider = staticmethod(lambda pid: providers.get((pid or "").strip()))
        resolve_failover_chain = staticmethod(lambda primary: [primary])

    _SERVICE = Service()
    monkeypatch.setattr(config_module.ModelConfigService, "get_instance", Service.get_instance)
    state = model_cache.process_state()
    monkeypatch.setattr(state, "model_cache", {})
    monkeypatch.setattr(state, "cached_version", -1)
    return SimpleNamespace(built=built, roles=roles)


async def _run(request: AgentRequest, *, context_provider="", context_chat_mode=None, enable_thinking=True):
    """Assemble like the factory, then reply once like the hook adapter does."""
    pinned, model = await factory_selection.model_selection(
        request, AssemblyScope()
    )
    # ``middleware_stack`` seeds the runtime state from the request; the per-reply
    # request context then overwrites an unpinned run's provider (loops send none).
    state = SimpleNamespace(
        model_pinned=pinned,
        model_provider_id=(request.model_provider_id or "") if pinned else context_provider,
        chat_mode=context_chat_mode or request.chat_mode,
        enable_thinking=enable_thinking,
    )
    agent = SimpleNamespace(model=model, state=state)
    decision = select_model(
        Invocation.create(
            stage=HookStage.BEFORE_RUN,
            run_id="",
            operation_name="agent_reply",
            data={"runtime": model_selection_input(agent)},
        )
    )
    apply_model_selection(agent, SimpleNamespace(data=dict(decision.patch or {}), run_id=""))
    return model, agent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_kwargs, expected, pinned",
    [
        ({"plan_mode": True, "chat_mode": "high"}, _PLAN, True),
        ({"model_role": "loop_reviewer", "chat_mode": "fast"}, _REVIEW, True),
        # A selected provider still wins over the role.
        ({"plan_mode": True, "model_provider_id": "picked-p", "chat_mode": "low"}, _PICKED, False),
    ],
)
async def test_runs_are_sent_to_the_role_or_selected_model(world, request_kwargs, expected, pinned):
    request = AgentRequest(**request_kwargs)
    assembled, agent = await _run(request, context_provider=request.model_provider_id or "")

    assert (agent.model.model, agent.model.mode) == (expected.model_name, request_kwargs["chat_mode"])
    # The run is labelled with the provider it actually calls (vision, budget, usage).
    assert agent.state.model_provider_id == expected.provider_id
    assert agent.state.model_pinned is pinned
    assert agent.model is assembled


@pytest.mark.asyncio
async def test_unassigned_role_falls_back_to_the_main_model(world):
    del world.roles["loop_reviewer"]
    _, agent = await _run(AgentRequest(model_role="loop_reviewer", chat_mode="medium"))
    assert agent.model.model == "main-model"
    assert agent.state.model_pinned is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_kwargs",
    [
        {"model_provider_id": "picked-p", "chat_mode": "high"},
        {"model_provider_id": "", "chat_mode": "medium"},
        {"model_provider_id": "", "chat_mode": "max"},
    ],
)
async def test_unpinned_runs_are_assembled_on_the_instance_before_run_keeps(world, request_kwargs):
    context = {"context_provider": request_kwargs["model_provider_id"]}
    assembled, agent = await _run(AgentRequest(**request_kwargs), **context)

    assert agent.model is assembled
    # One construction per (model, mode) for the process, none per turn.
    assert len(world.built) == 1
    again, agent = await _run(AgentRequest(**request_kwargs), **context)
    assert again is assembled and agent.model is assembled
    assert len(world.built) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chat_mode, enable_thinking, expected",
    [(None, True, "medium"), (None, False, "fast"), ("bogus", True, "medium"), ("turbo", True, "turbo")],
)
async def test_missing_chat_mode_follows_the_thinking_switch(world, chat_mode, enable_thinking, expected):
    _, agent = await _run(
        AgentRequest(chat_mode=chat_mode), context_chat_mode=chat_mode, enable_thinking=enable_thinking
    )
    assert agent.model.mode == ("fast" if expected == "turbo" else expected)


def _child(**kwargs) -> SimpleNamespace:
    return SimpleNamespace(**{"temperature": None, "max_tokens": None, "timeout": None, "model_provider_id": None, **kwargs})


@pytest.mark.asyncio
async def test_child_with_its_own_provider_is_built_fresh_and_pinned(world):
    request = AgentRequest(model_provider_id="picked-p", chat_mode="high", user_agent=_child())
    assembled, agent = await _run(request)
    assert agent.state.model_pinned is True
    assert agent.model is assembled and agent.model.model == "picked-model"
    assert world.built == [("picked-model", "high")]


_LOST = _child(model_provider_id="gone-p")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_kwargs, expected",
    [
        ({"plan_mode": True}, "plan-p"),
        ({"model_provider_id": "picked-p", "plan_mode": True}, "picked-p"),
        ({"user_agent": _child(model_provider_id="picked-p"), "plan_mode": True}, "picked-p"),
        # An unknown child provider falls back to the selection, then the role, then main_agent.
        ({"user_agent": _LOST, "model_provider_id": "picked-p"}, "picked-p"),
        ({"user_agent": _LOST, "plan_mode": True}, "plan-p"),
        ({"user_agent": _child(max_tokens=100)}, "main-p"),
    ],
)
async def test_tools_are_assembled_for_the_provider_the_model_comes_from(world, request_kwargs, expected):
    request = AgentRequest(**request_kwargs)
    assert factory_selection.run_model_choice(request, None).provider_id == expected
    await _run(request, context_provider=request.model_provider_id or "")
    assert request.model_provider_id == expected


def test_the_administrators_shared_subagent_model_beats_the_childs_own(world):
    request = AgentRequest(user_agent=_child(model_provider_id="picked-p"))
    assert factory_selection.run_model_choice(request, _cfg("shared-p", "m")).provider_id == "shared-p"
